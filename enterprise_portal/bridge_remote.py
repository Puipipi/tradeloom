"""Narrow ERPNext transport. Only the service may build transactions."""
import json
import re
from urllib.parse import quote

from workbench.erpnext.client import ErpNextError

DOCUMENTS = frozenset(('Sales Order', 'Purchase Order', 'Purchase Receipt', 'Delivery Note',
                       'Stock Entry', 'Sales Invoice', 'Purchase Invoice', 'Payment Entry'))
MASTER = {
    'customers': 'Customer', 'suppliers': 'Supplier', 'items': 'Item', 'materials': 'Item',
    'product_uoms': 'UOM', 'uoms': 'UOM', 'warehouse': 'Warehouse', 'wip_warehouse': 'Warehouse',
    'finished_warehouse': 'Warehouse', 'rejected_warehouse': 'Warehouse',
    'expense_account': 'Account', 'income_account': 'Account', 'receivable_account': 'Account',
    'payable_account': 'Account', 'bank_account': 'Account', 'cost_center': 'Cost Center',
    'mode_of_payment': 'Mode of Payment', 'price_list': 'Price List', 'buying_price_list': 'Price List',
}
READABLE = DOCUMENTS | frozenset(MASTER.values()) | {'Company','Work Order','Quotation','BOM'}
ERRORS = {
    'invalid_configuration': '服务配置无效，请核对服务器设置。',
    'not_configured': '请先启用 ERPNext 连接。',
    'unauthorized': 'ERPNext 认证失败，请更新连接凭据。',
    'forbidden': 'ERPNext 拒绝本次操作，请检查企业、单据及角色权限。',
    'not_found': 'ERPNext 未找到指定记录，请核对账套及完整单号。',
    'rate_limited': 'ERPNext 正忙，稍后重试。',
    'invalid_arguments': 'ERPNext 业务校验未通过，请检查必填项、账期、关联单及库存。',
    'invalid_response': 'ERPNext 返回的记录无法核实。',
    'conflict': 'ERPNext 记录已变化，请刷新后复核。',
    'unavailable': '暂时无法连接 ERPNext，请检查服务及网络。',
}


class Problem(Exception):
    """Only messages written by the bridge may be displayed or recorded."""


def safe_error(error):
    return ERRORS.get(error.code, '未能确认 ERPNext 处理结果，请核对远端单据。')


def valid_name(name):
    if (not isinstance(name, str) or not name or len(name) > 255 or name.strip() != name
            or name in ('.','..') or any(ord(c) < 32 for c in name)):
        raise Problem('请核对 ERPNext 记录的完整编号。')
    return name


def resource(client, kind):
    if kind not in READABLE:
        raise Problem('不支持此类记录。')
    return client.site_url + '/api/resource/' + quote(kind, safe='')


def get(client, kind, name):
    result = client._request_json('GET', resource(client, kind)+'/'+quote(valid_name(name), safe=''))
    data = result.get('data')
    if not isinstance(data, dict) or data.get('doctype') != kind or data.get('name') != name:
        raise ErpNextError('invalid_response', '记录标识不符')
    return data


def search(client, kind, term, company):
    if kind not in READABLE - DOCUMENTS - {'Quotation'}:
        raise Problem('请选择有效的基础资料。')
    filters = [['name', 'like', '%' + term[:80] + '%']]
    if kind in {'Account','Warehouse','Cost Center','Work Order','BOM'}:
        filters.append(['company','=',company])
    data = client._request_json('GET',resource(client,kind),params={
        'fields':'["name"]', 'filters':json.dumps(filters), 'limit_page_length':'30',
        'order_by':'name asc'}).get('data')
    if not isinstance(data,list):
        raise ErpNextError('invalid_response','资料无效')
    return [valid_name(d.get('name')) for d in data[:30] if isinstance(d,dict)]


def master(client, key, name, company, currency):
    kind = MASTER.get(key)
    doc = get(client, kind, name)
    if any(doc.get(k) for k in ('disabled','is_group','is_frozen') if doc.get(k) not in ('No','0')):
        raise Problem('不能选择停用、冻结或汇总记录。')
    if kind in ('Account','Warehouse','Cost Center') and doc.get('company') != company:
        raise Problem('请选择本公司所属的记录。')
    if kind == 'Account':
        account_types = {'receivable_account':{'Receivable'}, 'payable_account':{'Payable'},
                         'bank_account':{'Bank','Cash'}}
        if key in account_types and doc.get('account_type') not in account_types[key]:
            raise Problem('科目类别与业务用途不符。')
        if doc.get('account_currency') != currency:
            raise Problem('当前科目与本位币不一致。')
        if key in ('expense_account','income_account') and doc.get('root_type') != key.split('_')[0].title():
            raise Problem('请核对收入或成本科目的类型。')
    if kind == 'Price List':
        if (not doc.get('enabled') or doc.get('currency') != currency or
                not doc.get('buying' if key == 'buying_price_list' else 'selling')):
            raise Problem('请核对价目表用途、币种和启用状态。')
    if kind == 'Item' and (not doc.get('is_stock_item') or doc.get('has_variants')):
        raise Problem('请选择具体的库存物料，不能使用模板。')
    if kind == 'Mode of Payment' and not doc.get('enabled'):
        raise Problem('此付款方式已停用。')
    return doc


NUMERIC = frozenset("""
    qty rate received_qty rejected_qty conversion_factor conversion_rate price_list_rate
    plc_conversion_rate basic_rate transfer_qty basic_amount amount tax_amount paid_amount
    received_amount allocated_amount source_exchange_rate target_exchange_rate fg_completed_qty
    exchange_rate
""".split())


def encode(value, field=None):
    # Frappe performs arithmetic before coercion on some stock and invoice fields.
    # Emit exact decimal JSON numbers while retaining leading zeroes in identifiers.
    if isinstance(value, dict):
        return '{'+','.join(json.dumps(k)+':'+encode(v,k) for k,v in value.items())+'}'
    if isinstance(value, list):
        return '['+','.join(encode(v) for v in value)+']'
    if field in NUMERIC and isinstance(value,str):
        if not re.fullmatch(r'-?(0|[1-9][0-9]*)(\.[0-9]+)?',value):
            raise Problem('请核对数量或金额格式。')
        return value
    return json.dumps(value,ensure_ascii=False,allow_nan=False)


def write(client, kind, payload, submit=False):
    if kind not in DOCUMENTS:
        raise Problem('此单据不可写入。')
    if submit:
        if payload.get('docstatus') != 0 or payload.get('doctype') != kind:
            raise Problem('仅可提交已核对的草稿。')
        url = client.site_url + '/api/method/frappe.client.submit'
        body = {'doc':json.dumps(payload, ensure_ascii=False, allow_nan=False)}
    else:
        if {'name','doctype','docstatus','modified','amended_from','owner','flags'} & payload.keys():
            raise Problem('单据元数据不允许覆盖。')
        url,body = resource(client,kind), payload
    result = client._request_json('POST',url,body=encode(body).encode())
    record = result.get('message' if submit else 'data')
    if (not isinstance(record,dict) or record.get('doctype') != kind
            or (submit and record.get('name') != payload['name'])):
        raise ErpNextError('invalid_response','回执无效')
    return valid_name(record.get('name'))
