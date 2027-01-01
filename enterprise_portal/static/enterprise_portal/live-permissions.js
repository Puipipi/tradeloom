"use strict";
(() => {
  const initial = document.querySelector('meta[name="enterprise-policy-revision"]')?.content;
  if (!initial) return;
  const endpoint = new URL('/enterprise/capabilities/?ui=1', location.origin).href;
  let checking = false, stopped = false, unavailable = false, generation = 0;
  const blocked = new Map();
  const notice = document.createElement('p');
  notice.setAttribute('role', 'status');
  notice.hidden = true;
  notice.style.cssText = 'position:fixed;bottom:12px;left:12px;right:12px;padding:12px;z-index:9999;background:#fff4d6;color:#493700;border:1px solid #cba94b';
  document.body.append(notice);
  const taskPane = location.pathname === '/enterprise/workbench/panes/trade-tasks/';
  const office = location.pathname === '/enterprise/workbench/panes/trade-operations/';
  let pane = document.querySelector('body > main.trade');
  const workerReport = taskPane && document.documentElement.dataset.tradeloomDesktop !== '1' &&
    document.body.classList.contains('report-page');
  const officeReport = office && document.body.classList.contains('report-page') && !!pane?.querySelector('#step-form');
  const stockForm = (office || taskPane) && !!pane?.querySelector('#step-form #inspection-size');
  if (!workerReport && !officeReport && !stockForm) pane = null;
  let held = false, returnTo = null, queued = false, retryCheck = null;
  const checkingText = workerReport ? '正在核对权限，日报已暂时隐藏。请保持本页打开。'
    : '正在核对权限，当前单据已暂时隐藏。请保持本页打开。';
  function conceal() {
    if (!pane || held || stopped) return;
    held = true;
    returnTo = pane.contains(document.activeElement) ? document.activeElement : null;
    returnTo?.blur();
    pane.hidden = true;
    notice.hidden = false;
    notice.textContent = checkingText;
  }
  function resume() {
    if (pane && !stopped) {
      conceal();
      if (!workerReport) {
        notice.hidden = false;
        notice.textContent = checkingText;
      }
      // A poll started before this return cannot authorize the restored pane.
      if (checking) { generation++; queued = true; return; }
    }
    check();
  }
  function privileged(element) {
    if (element === retryCheck) return false;
    const form = element.closest('form');
    if (form?.getAttribute('action') === '/accounts/logout/') return false;
    return Boolean(element.closest('button,input[type=submit]') || element.closest('a[href^="/enterprise/console/"],a[href^="/enterprise/business/"],a[href^="/enterprise/workbench/panes/products/"],a[href^="/enterprise/workbench/panes/customers/"],a[href^="/admin/"]'));
  }
  function availability(value, restoring = false) {
    const recovered = unavailable && value;
    unavailable = !value;
    notice.hidden = value;
    if (!value && held && workerReport && !restoring) {
      // Keep the same focused control across failed background polls.
      if (!retryCheck) {
        notice.textContent = '暂时无法核对权限，日报已隐藏，不能保存。未提交的内容已保留，请勿刷新或关闭本页。联网后会重新核对，不会自动提交。 ';
        retryCheck = document.createElement('button');
        retryCheck.type = 'button';
        retryCheck.textContent = '重新核对权限';
        retryCheck.addEventListener('click', check);
        notice.append(retryCheck);
      }
    } else {
      retryCheck = null;
      notice.textContent = value ? '' : restoring && pane ? checkingText :
        held ? '暂时无法核对权限，当前单据已隐藏。未提交的内容已保留，请勿刷新或关闭本页。联网后会重新核对。' :
        '暂时无法核对权限，新增操作已暂停；连接恢复后会自动继续。未提交的内容已保留。';
    }
    if (value) {
      for (const [element, previous] of blocked) {
        if (!element.isConnected) continue;
        element.inert = previous.inert;
        if (previous.aria === null) element.removeAttribute('aria-disabled'); else element.setAttribute('aria-disabled', previous.aria);
      }
      blocked.clear();
      if (held && pane) {
        pane.hidden = false;
        held = false;
        const field = returnTo;
        returnTo = null;
        if (field?.isConnected && document.activeElement === document.body &&
            !field.closest('[hidden],[inert],[aria-disabled="true"],:disabled')) {
          field.focus({preventScroll:true});
        }
      }
      if (recovered) window.dispatchEvent(new Event('enterprise-policy-ready'));
    } else {
      for (const element of document.querySelectorAll('button,input[type=submit],a')) {
        if (!privileged(element) || blocked.has(element)) continue;
        blocked.set(element, { inert: element.inert, aria: element.getAttribute('aria-disabled') });
        element.inert = true;
        element.setAttribute('aria-disabled', 'true');
      }
    }
  }
  for (const name of ['click', 'submit']) document.addEventListener(name, event => {
    if ((unavailable || held) && (name === 'submit' ? event.target.getAttribute('action') !== '/accounts/logout/' : privileged(event.target))) {
      event.preventDefault(); event.stopImmediatePropagation();
    }
  }, true);
  function replace(target) {
    stopped = true;
    if (pane) { pane = null; returnTo = null; retryCheck = null; blocked.clear(); }
    const message = document.createElement('p');
    message.textContent = '权限已更新，正在打开当前可访问的页面…';
    // Older Android WebViews have no replaceChildren. Clear restricted data before navigation.
    document.body.textContent = '';
    document.body.append(message);
    if (target === '/enterprise/' && document.documentElement.dataset.tradeloomDesktop === '1') {
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.textContent = '重新核对权限';
      retry.addEventListener('click', () => location.replace(target));
      document.body.append(retry);
    }
    location.replace(target);
  }
  const overview = '/enterprise/workbench/panes/overview/';
  // A desktop task pane cannot navigate to the overview. Its host intercepts
  // the enterprise root to recheck access, including after a stale 403.
  const taskExit = () => document.documentElement.dataset.tradeloomDesktop === '1' ? '/enterprise/' : overview;
  if (taskPane) document.querySelector('a.tl-home[href="' + overview + '"]')?.addEventListener('click', event => {
    const target = taskExit();
    if (target === overview) return;
    event.preventDefault();
    replace(target);
  });
  async function check(event) {
    if (stopped || document.visibilityState !== 'visible') return;
    if (retryCheck && event?.currentTarget === retryCheck) {
      retryCheck.setAttribute('aria-disabled', 'true');
      retryCheck.textContent = '正在核对权限…';
    }
    if (checking) return;
    checking = true;
    const epoch = generation, url = location.href;
    let deadline;
    try {
      // Older Android WebViews lack AbortSignal.timeout.
      let signal;
      if (typeof AbortSignal.timeout === 'function') {
        signal = AbortSignal.timeout(8000);
      } else {
        const controller = new AbortController();
        signal = controller.signal;
        deadline = setTimeout(() => controller.abort(), 8000);
      }
      const response = await fetch(endpoint, {credentials:'same-origin', cache:'no-store', redirect:'manual', signal});
      if (stopped || epoch !== generation || location.href !== url) return;
      if (response.type === 'opaqueredirect' || response.status === 401 || response.status === 403) { replace('/enterprise/'); return; }
      if (!response.ok || response.redirected || response.url !== endpoint) throw new Error('Policy unavailable');
      const policy = await response.json();
      if (stopped || epoch !== generation || location.href !== url) return;
      const localOwner = policy.authentication?.windows_local_owner === true && policy.role === 'owner'
        && location.protocol === 'http:' && location.hostname === '127.0.0.1' && Number(location.port) >= 1024;
      if (!/^[a-f0-9]{64}$/.test(policy.ui_revision) || !policy.capabilities
          || (!localOwner && policy.authentication?.email_verified !== true)) throw new Error('Policy unavailable');
      if (policy.ui_revision !== initial) {
        if (taskPane) {
          // The member might still have other duties but no longer own the open one.
          replace(policy.capabilities.trade_tasks ? location.pathname : taskExit());
          return;
        }
        const consolePage = location.pathname.startsWith('/enterprise/console/');
        const kind = location.pathname.match(/^\/enterprise\/business\/(products|customers|quotations|orders)\//)?.[1]
          || location.pathname.match(/^\/enterprise\/workbench\/panes\/(products|customers)\//)?.[1];
        const customerDetail = /^\/enterprise\/workbench\/panes\/customers\/[a-f0-9]{32}\/$/.test(location.pathname);
        const candidatePath = '/enterprise/workbench/panes/customers/candidates/';
        const canOpenCandidates = policy.capabilities.customer_event_create || policy.capabilities.customer_alias_decide;
        if (location.pathname === candidatePath && !canOpenCandidates) {
          replace('/enterprise/workbench/panes/customers/'); return;
        }
        if (new RegExp('^' + candidatePath + '[a-f0-9]{32}/(?:record|alias)/$').test(location.pathname)) {
          replace(canOpenCandidates ? candidatePath : '/enterprise/workbench/panes/customers/'); return;
        }
        const followup = location.pathname.match(/^(\/enterprise\/workbench\/panes\/customers\/[a-f0-9]{32}\/)followup\/[a-f0-9]{32}\/$/);
        if (followup) {
          replace(policy.capabilities.customer_alias_data ? followup[1] : '/enterprise/workbench/panes/customers/');
          return;
        }
        const capability = customerDetail ? 'customer_alias_data' : {products:'business_data',customers:'customer_data',quotations:'quotation_data',orders:'order_followup'}[kind];
        replace(consolePage ? (policy.console_access ? '/enterprise/console/' + location.hash : '/enterprise/') : (capability && !policy.capabilities[capability]) ? '/enterprise/' : url);
      } else availability(true);
    } catch {
      if (!stopped && epoch === generation && location.href === url) availability(false);
    } finally {
      if (deadline !== undefined) clearTimeout(deadline);
      checking = false;
      if (retryCheck?.hasAttribute('aria-disabled')) {
        retryCheck.removeAttribute('aria-disabled');
        retryCheck.textContent = '重新核对权限';
      }
      if (queued) { queued = false; check(); }
    }
  }
  let timer = setInterval(check, 5000);
  window.addEventListener('focus', resume);
  if (pane) window.addEventListener('online', () => { if (held) check(); });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') resume();
    else if (pane) { generation++; conceal(); }
  });
  window.addEventListener('pagehide', event => {
    if (workerReport || event.persisted) conceal();
    generation++; stopped = true; clearInterval(timer); timer = null;
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) { generation++; stopped = false; timer = setInterval(check, 5000); availability(false, true); resume(); }
  });
  check();
})();
