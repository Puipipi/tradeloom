from django.core.management.base import BaseCommand, CommandError
from enterprise_portal.bridge_refresh import run_batch


class Command(BaseCommand):
    help = '只读回查已绑定的 ERPNext 单据，绝不自动建单或提交。'

    def add_arguments(self, parser):
        parser.add_argument('--limit',type=int,default=25)

    def handle(self,*args,**kwargs):
        limit=kwargs['limit']
        if not 1<=limit<=200:
            raise CommandError('每次可核对 1 到 200 个订单。')
        result=run_batch(limit)
        self.stdout.write('已查 {checked}，失败 {failed}，版本变化 {changed}'.format(**result))
        if result['failed']:
            raise CommandError('部分账套暂时无法核对，已记录下次重试时间。')
