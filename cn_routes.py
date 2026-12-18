"""A-share research snapshots and authenticated annotations."""
import hmac
import re
from cn_cycle_engine import PHASES, ROLES, build_cockpit_payload
from cn_research import dump
from fastapi import APIRouter, HTTPException, Request, Response, BackgroundTasks
from starlette.concurrency import run_in_threadpool


def research_router(research, token_provider=lambda: "", *, local_write=False):
    router=APIRouter()
    def check_date(date):
        if date is not None:
            from datetime import date as Date
            try:
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',date):raise ValueError()
                Date.fromisoformat(date)
            except ValueError:raise HTTPException(400,'交易日格式应为YYYY-MM-DD')

    @router.get('/api/cn/research')
    async def snapshot(response:Response,date:str|None=None):
        check_date(date)
        response.headers['Cache-Control']='no-store'
        return await run_in_threadpool(research.report,date)

    @router.get('/api/cn/relay')
    async def relay(response:Response,date:str|None=None):
        check_date(date)
        response.headers['Cache-Control']='no-store'
        return await run_in_threadpool(research.relay_report,date)

    def auth(request):
        token=token_provider()
        supplied=request.headers.get('x-api-token','')
        local=local_write and request.client and request.client.host in ('127.0.0.1','::1','testclient')
        return dict(enabled=bool(token or local),authorized=bool(hmac.compare_digest(token.encode(),supplied.encode()) if token else local))

    def require(request):
        state=auth(request)
        if not state['authorized']:
            raise HTTPException(401 if state['enabled'] else 403,'人工标定需有效写权限口令')

    @router.get('/api/cn/auth/status')
    async def auth_status(request:Request,response:Response):
        response.headers['Cache-Control']='no-store'
        return auth(request)

    @router.get('/api/cn/cockpit')
    async def cockpit(response:Response,date:str|None=None,days:int=22):
        check_date(date)
        if not 1<=days<=30:
            raise HTTPException(400,'days 应在 1–30 之间')
        response.headers['Cache-Control']='no-store'
        return await run_in_threadpool(build_cockpit_payload,research,date,days)

    @router.post('/api/cn/backfill',status_code=202)
    async def backfill(request:Request, tasks:BackgroundTasks, days:int=22):
        require(request)
        if not 1<=days<=30:
            raise HTTPException(400,'days 应在 1–30 之间')
        tasks.add_task(research.backfill_daily_history,days)
        return {'status':'accepted'}

    async def save(request,section,body):
        require(request)
        keys={'role':('trade_date','symbol'),'cycle':('cycle_id',),'journal':('trade_date',)}[section]
        if any(not isinstance(body.get(k),str) or not body[k].strip() for k in keys):
            raise HTTPException(400,'缺少标定主键')
        for k in ('trade_date','start_date','end_date','node_date'):
            if k in body:
                if body[k] is not None and not isinstance(body[k],str):
                    raise HTTPException(400,'交易日格式应为YYYY-MM-DD')
                check_date(body[k])
        if section=='cycle' and body.get('start_date') and body.get('end_date') and body['start_date']>body['end_date']:
            raise HTTPException(400,'结束日须不早于起始日')
        if section=='role' and not re.fullmatch(r'[0-9]{6}',body['symbol']):
            raise HTTPException(400,'股票代码应为六位数字')
        for k,allowed in [('role',ROLES),('phase_override',PHASES)]:
            if body.get(k) is not None and body[k] not in allowed:
                raise HTTPException(400,'标定类型无效')
        if 'tomorrow_anchors_json' in body:
            raise HTTPException(400,'请使用结构化 tomorrow_anchors')
        if 'tomorrow_anchors' in body:
            anchors=body.pop('tomorrow_anchors')
            if not isinstance(anchors,dict) or any(k not in ('emotion','entry','exclusion') or not isinstance(v,str) or len(v)>2000 for k,v in anchors.items()):
                raise HTTPException(400,'明日锚定格式无效')
            body['tomorrow_anchors_json']=dump(anchors)
        for k,v in body.items():
            if k in ('delete','is_promoted'):
                if type(v) is not bool:
                    raise HTTPException(400,'标记应为布尔值')
            elif v is not None and (not isinstance(v,str) or len(v)>10000):
                raise HTTPException(400,'标定文本格式无效')
        try:
            await run_in_threadpool(research.save_annotation,section,body)
        except ValueError as exc:
            raise HTTPException(400,str(exc))
        return {'ok':True}

    @router.post('/api/cn/overrides/role')
    async def role(request:Request,body:dict):
        return await save(request,'role',body)

    @router.post('/api/cn/overrides/cycle')
    async def cycle(request:Request,body:dict):
        return await save(request,'cycle',body)

    @router.post('/api/cn/journal')
    async def journal(request:Request,body:dict):
        return await save(request,'journal',body)

    from cn_execution_routes import execution_router
    router.include_router(execution_router(research, token_provider))
    return router
