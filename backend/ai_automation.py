"""Opt-in premarket Agent work with transactional daily budget reservations."""
import json
from dataclasses import replace
from datetime import timedelta
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .credentials import VaultError
from .intelligence import stamp
from .market import utcnow
from .providers import AgentInput, call_agent, prepare_agent, provider_client, route_revision, safe_error

ROLES=('intelligence','audit')
OUTPUT_LIMIT=500
BUDGET_ZONE=ZoneInfo('Asia/Singapore')


class PriceCeiling(BaseModel):
    input: int = Field(ge=0,le=1_000_000_000)
    output: int = Field(ge=0,le=1_000_000_000)


class GrantInput(BaseModel):
    confirmed: bool
    symbols: list[str] = Field(min_length=1,max_length=20)
    daily_tokens: int = Field(ge=1,le=2_000_000)
    daily_microusd: int = Field(ge=1,le=10_000_000)
    max_events: int = Field(default=1,ge=1,le=5)
    enable_schedule: bool = False
    protocols: dict[Literal['intelligence','audit'],Literal['responses','chat']] = Field(default_factory=dict)
    expected_routes: dict[str,str] | None = None
    expected_authorization: int | None = None
    prices: dict[Literal['intelligence','audit'],PriceCeiling]


def cost(rate,input_tokens,output_tokens):
    return (rate['input']*input_tokens+rate['output']*output_tokens+999_999)//1_000_000


class AgentAutomation:
    def __init__(self,store,instrument,clock=utcnow,client_factory=provider_client):
        self.store=store
        self.instrument=instrument
        self.clock=clock
        self.client_factory=client_factory
        with store.events.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS ai_authorizations(id INTEGER PRIMARY KEY,grant_id TEXT NOT NULL,
                    state TEXT NOT NULL,decided_at TEXT NOT NULL,policy TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS ai_budget_ledger(id TEXT PRIMARY KEY,grant_id TEXT NOT NULL,
                    day TEXT NOT NULL,symbol TEXT NOT NULL,event_id TEXT NOT NULL,agent TEXT NOT NULL,
                    state TEXT NOT NULL,created_at TEXT NOT NULL,tokens INTEGER NOT NULL,microusd INTEGER NOT NULL,
                    result_id TEXT,detail TEXT,UNIQUE(agent,event_id));
                CREATE INDEX IF NOT EXISTS ai_budget_day ON ai_budget_ledger(day);
                CREATE TRIGGER IF NOT EXISTS ai_auth_no_update BEFORE UPDATE ON ai_authorizations
                    BEGIN SELECT RAISE(ABORT,'immutable authorization'); END;
                CREATE TRIGGER IF NOT EXISTS ai_auth_no_delete BEFORE DELETE ON ai_authorizations
                    BEGIN SELECT RAISE(ABORT,'immutable authorization'); END;
            ''')

    @staticmethod
    def current(db):
        row=db.execute('SELECT * FROM ai_authorizations ORDER BY id DESC LIMIT 1').fetchone()
        return (dict(row),json.loads(row['policy'])) if row else ({'state':'disabled'},None)

    def day(self):
        return self.clock().astimezone(BUDGET_ZONE).date().isoformat()

    @staticmethod
    def spent(db,day):
        return db.execute('SELECT COALESCE(sum(tokens),0),COALESCE(sum(microusd),0) FROM ai_budget_ledger WHERE day=?',(day,)).fetchone()

    def routes(self):
        result={}
        for role in ROLES:
            try:
                route,revision=route_revision(self.store,role)
            except HTTPException:
                result[role]={'problem':'missing_route'}
                continue
            item={'model':route['model'],'revision':revision,'provider':route['provider'],
                  'protocol':route['protocol'] or route['default_protocol']}
            try:
                self.store.connection(route['provider'],route['model'],route['protocol'])
            except (HTTPException,VaultError,ValueError):
                item['problem']='missing_key'
            result[role]=item
        return result

    def public(self):
        day=self.day()
        with self.store.events.connect() as db:
            current,policy=self.current(db)
            tokens,microusd=self.spent(db,day)
            entries=[dict(row) for row in db.execute('''SELECT symbol,agent,state,created_at,tokens,microusd,detail
                FROM ai_budget_ledger WHERE day=? ORDER BY created_at DESC LIMIT 25''',(day,))]
        return {'state':current['state'],'policy':policy,'authorization_id':current.get('id',0),
                'current_routes':self.routes(),'day':day,'tokens':tokens,'microusd':microusd,'entries':entries}

    def grant(self,request:GrantInput):
        if not request.confirmed or set(request.prices)!=set(ROLES):
            raise HTTPException(422,'请确认自动调用费用，并填写两路模型的最高单价。')
        for symbol in request.symbols:
            self.instrument(symbol)
        policy=request.model_dump(exclude={'confirmed','enable_schedule','protocols','expected_routes','expected_authorization'})
        policy['symbols']=list(dict.fromkeys(request.symbols))
        policy['routes']={}
        routes=self.routes()
        for role,route in routes.items():
            if route.get('problem'):
                raise HTTPException(409,'请先配置情报和审核模型，并检查本机凭据。')
            if request.expected_routes is not None and request.expected_routes.get(role)!=route['revision']:
                raise HTTPException(409,'模型设置已改变，请刷新后重新确认。')
            protocol=route['protocol']
            if protocol=='auto':
                protocol=request.protocols.get(role)
            if not protocol:
                raise HTTPException(422,'请为自动分析选择 Responses 或 Chat Completions。')
            policy['routes'][role]={'revision':route['revision'],'model':route['model'],'protocol':protocol}
        with self.store.events.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            current,_=self.current(db)
            if request.expected_authorization is not None and current.get('id',0)!=request.expected_authorization:
                raise HTTPException(409,'授权已改变，请刷新后重新确认。')
            if request.enable_schedule:
                db.executemany("""INSERT INTO prediction_schedule(symbol,enabled) VALUES(?,1)
                    ON CONFLICT(symbol) DO UPDATE SET enabled=1""",[(symbol,) for symbol in policy['symbols']])
            db.execute('INSERT INTO ai_authorizations(grant_id,state,decided_at,policy) VALUES(?,?,?,?)',
                       (uuid4().hex,'active',stamp(self.clock()),json.dumps(policy,ensure_ascii=False)))
        return self.public()

    def transition(self,action):
        allowed={'pause':('active','paused'),'resume':('paused','active')}
        with self.store.events.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            entry,policy=self.current(db)
            current=entry['state']
            if action in allowed and current==allowed[action][0]:
                state=allowed[action][1]
            elif action=='revoke' and current in ('active','paused'):
                state='revoked'
            else:
                raise HTTPException(409,'当前状态无法执行此操作。')
            db.execute('INSERT INTO ai_authorizations(grant_id,state,decided_at,policy) VALUES(?,?,?,?)',
                       (entry['grant_id'],state,stamp(self.clock()),json.dumps(policy,ensure_ascii=False)))
        return self.public()

    def reserve(self,body,plan):
        identifier=uuid4().hex
        # UTF-8 byte size overestimates typical text tokenization. Reserve the full
        # output cap and additional protocol framing before sending anything upstream.
        input_tokens=len((plan.text+plan.prompt).encode('utf-8'))+256
        tokens=input_tokens+OUTPUT_LIMIT
        day=self.day()
        with self.store.events.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            entry,policy=self.current(db)
            if entry['state']!='active' or body.symbol not in policy['symbols']:
                return None,'not_authorized'
            approved=policy['routes'][body.agent]
            if plan.revision!=approved['revision'] or plan.cfg.protocol!=approved['protocol']:
                return None,'route_changed'
            if db.execute("SELECT 1 FROM ai_budget_ledger WHERE day=? AND state IN ('reserved','unknown_usage')",(day,)).fetchone():
                return None,'unconfirmed_usage'
            rate=policy['prices'][body.agent]
            maximum=cost(rate,input_tokens,OUTPUT_LIMIT)
            used_tokens,used_cost=self.spent(db,day)
            if used_tokens+tokens>policy['daily_tokens'] or used_cost+maximum>policy['daily_microusd']:
                return None,'daily_limit'
            written=db.execute('INSERT OR IGNORE INTO ai_budget_ledger VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                (identifier,entry['grant_id'],day,body.symbol,body.event_id,body.agent,'reserved',stamp(self.clock()),tokens,maximum,None,None)).rowcount
        return ((identifier,rate,input_tokens,maximum),'reserved') if written else (None,'already_attempted')

    def settle(self,reservation,record=None):
        identifier,rate,input_ceiling,cost_ceiling=reservation
        usage=(record.get('usage') or {}) if record else {}
        sent=usage.get('input_tokens',usage.get('prompt_tokens'))
        received=usage.get('output_tokens',usage.get('completion_tokens'))
        total=usage.get('total_tokens')
        if (type(sent) is int and type(received) is int and 0<=sent<=input_ceiling and 0<=received<=OUTPUT_LIMIT and
                (total is None or total==sent+received)):
            actual=cost(rate,sent,received)
            if actual<=cost_ceiling:
                with self.store.events.connect() as db:
                    db.execute("UPDATE ai_budget_ledger SET state='settled',tokens=?,microusd=?,result_id=? WHERE id=?",
                               (sent+received,actual,record['id'],identifier))
                return 'settled'
        with self.store.events.connect() as db:
            db.execute("UPDATE ai_budget_ledger SET state='unknown_usage',result_id=?,detail=? WHERE id=?",
                       (record['id'] if record else None,'reserved ceiling retained',identifier))
        return 'unknown_usage'

    def run(self,symbol,anchor_close,deadline):
        with self.store.events.connect() as db:
            entry,policy=self.current(db)
            if entry['state']!='active' or symbol not in policy['symbols']:
                return {'source':'automatic-ai','status':'skipped','reason':'not_authorized','attempts':0}
            now=stamp(self.clock())
            events=db.execute('''SELECT e.id FROM intel_events e WHERE e.symbol=? AND e.captured_at>? AND e.captured_at<=?
                AND (e.published_at IS NULL OR e.published_at<=?) AND json_extract(e.payload,'$.category')='news'
                AND NOT EXISTS(SELECT 1 FROM agent_results a WHERE a.event_id=e.id AND a.agent='audit')
                ORDER BY e.captured_at DESC,e.id LIMIT ?''',(symbol,stamp(anchor_close),now,now,policy['max_events'])).fetchall()
        report=[]
        for event in events:
            for role in ROLES:
                if role=='intelligence' and self.store.latest_intelligence(symbol,event['id']):
                    continue
                remaining=(deadline-self.clock()).total_seconds()-5
                if remaining<8:
                    return {'source':'automatic-ai','status':'deadline','items':report}
                body=AgentInput(agent=role,symbol=symbol,event_id=event['id'])
                try:
                    plan=prepare_agent(self.store,body)
                except VaultError:
                    report.append({'agent':role,'status':'missing_key'})
                    break
                except HTTPException:
                    report.append({'agent':role,'status':'route_or_evidence_missing'})
                    break
                if plan.cfg.protocol=='auto':
                    protocol=policy['routes'][role]['protocol']
                    plan=replace(plan,cfg=plan.cfg.model_copy(update={'protocol':protocol}))
                reservation,status=self.reserve(body,plan)
                if not reservation:
                    report.append({'agent':role,'status':status})
                    break
                try:
                    result=call_agent(self.store,body,replace(plan,timeout=min(plan.timeout,remaining)),self.client_factory,
                                      output_limit=OUTPUT_LIMIT)
                except Exception as error:
                    self.settle(reservation)
                    report.append({'agent':role,'status':'upstream_or_validation_failed','detail':safe_error(error)})
                    break
                status=self.settle(reservation,result)
                report.append({'agent':role,'status':status,'id':result['id']})
                if status!='settled':
                    break
        if not events:
            return {'source':'automatic-ai','status':'skipped','reason':'no_new_events','attempts':0}
        return {'source':'automatic-ai','status':'checked','items':report}

    def router(self):
        router=APIRouter(prefix='/api/v1/agents/automation')
        router.add_api_route('',self.public,methods=['GET'])
        router.add_api_route('',self.grant,methods=['POST'])

        @router.post('/{action}')
        def change(action:Literal['pause','resume','revoke']):
            return self.transition(action)

        return router
