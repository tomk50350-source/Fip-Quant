"""Append-only release decisions backed by immutable research runs."""
import json
import math
from datetime import datetime

from .forward_eval import ALIGNMENT, evidence, public_cohort, recipe
from .market import instrument_config
from .model_validation import GATE_RATIO, MIN_REVIEW
from .quant import HORIZONS, VERSION

CANDIDATES = {'M05-LGB', 'M05-CB'}


def initialize_releases(connection):
    connection.executescript('''
        CREATE TABLE IF NOT EXISTS model_releases(
            id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, horizon INTEGER NOT NULL,
            decided_at TEXT NOT NULL, action TEXT NOT NULL, run_id TEXT, model TEXT, reason TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS releases_by_scope ON model_releases(symbol,horizon,id DESC);
        CREATE TRIGGER IF NOT EXISTS releases_no_update BEFORE UPDATE ON model_releases
            BEGIN SELECT RAISE(ABORT,'immutable release decision'); END;
        CREATE TRIGGER IF NOT EXISTS releases_no_delete BEFORE DELETE ON model_releases
            BEGIN SELECT RAISE(ABORT,'immutable release decision'); END;
    ''')


def qualification(result, model):
    if (result.get('version') != VERSION or model not in CANDIDATES or
            result.get('mode') not in ('no-ai','verified-ai') or
            result.get('research_manifest',{}).get('basis') != 'strict_observed'):
        raise ValueError('仅接受当前版本、严格按实际观察时间生成的候选实验。')
    metrics=result.get('metrics',{})
    candidate,baseline,combined=(metrics.get(code) for code in (model,'M00','M04-F'))
    calibration=result.get('calibration_losses',{})
    if (not candidate or not baseline or not combined or not result.get('snapshot') or
            not result.get('gate_history') or
            candidate['n'] != baseline['n'] or candidate['n'] < MIN_REVIEW or
            calibration.get(model,math.inf) >= calibration.get('M00',0)*GATE_RATIO or
            candidate['mae'] >= baseline['mae']*GATE_RATIO or
            result['snapshot']['price_gate'].get(model) != 'active'):
        raise ValueError('候选须在校准、完整留出期及最近成熟样本均通过原价格门槛。')
    return {'probability': combined['brier'] < baseline['brier']*GATE_RATIO,
            'interval': combined['interval_coverage'] >= baseline['interval_coverage'] and
                        combined['interval_width'] <= baseline['interval_width']}


def forward_qualification(connection,result,model,when):
    historical=qualification(result,model)
    mode=result['mode']
    plan=recipe(mode,model)
    if result.get('recipe')!=plan or result['research_manifest'].get('alignment')!=ALIGNMENT:
        raise ValueError('发布需要与实际盘前运行完全一致的固定候选配方。')
    combined=result.get('metrics',{}).get('fixed_candidate')
    base=result['metrics']['M00']
    if not combined or combined['n']!=base['n'] or combined['mae']>=base['mae']*GATE_RATIO:
        raise ValueError('实际固定融合权重须通过完整历史留出期的价格门槛。')
    row=connection.execute('SELECT * FROM forward_cohorts WHERE id=? AND symbol=? AND version=?',
                           (result.get('cohort'),result['symbol'],VERSION)).fetchone()
    cohort=public_cohort(row,connection)
    if not cohort or cohort['recipes'][mode]!=plan or result.get('training_end')!=cohort['train_through']:
        raise ValueError('发布需要同配方且未参与训练的前瞻验证批次。')
    forward=evidence(connection,cohort,instrument_config(result['symbol']),result['horizon'],mode,
                     datetime.fromisoformat(when))
    if not forward['qualified']:
        raise ValueError('前瞻验证尚未结束、样本不足，或价格没有通过原门槛。')
    f=forward['candidate']; b=forward['m00']
    return {'probability':historical['probability'] and combined['brier']<base['brier']*GATE_RATIO and
                f['probability_brier']<b['probability_brier']*GATE_RATIO,
            'interval':historical['interval'] and combined['interval_coverage']>=base['interval_coverage'] and
                combined['interval_width']<=base['interval_width'] and f['return_interval_covered']>=b['return_interval_covered'] and
                f['return_interval_width']<=b['return_interval_width']}


def decide(connection,symbol,horizon,when,action,reason,run_id=None,model=None,*,require_forward=False):
    if horizon not in HORIZONS or not reason.strip():
        raise ValueError('请选择支持的周期并填写发布或回滚原因。')
    if action=='promote':
        row=connection.execute('SELECT result FROM runs WHERE id=? AND symbol=? AND horizon=?',
                               (run_id,symbol,horizon)).fetchone()
        if not row:
            raise ValueError('当前股票和周期下找不到该实验。')
        result=json.loads(row['result'])
        if require_forward:
            forward_qualification(connection,result,model,when)
        else:
            qualification(result,model)
    elif action=='rollback':
        run_id=model=None
    else:
        raise ValueError('未知发布动作。')
    identifier=connection.execute('''INSERT INTO model_releases(symbol,horizon,decided_at,action,run_id,model,reason)
        VALUES(?,?,?,?,?,?,?)''',(symbol,horizon,when,action,run_id,model,reason.strip())).lastrowid
    return dict(connection.execute('SELECT * FROM model_releases WHERE id=?',(identifier,)).fetchone())


def select_releases(connection,symbol,until,*,require_forward=False):
    decisions={}
    for row in connection.execute('''SELECT d.*,r.result FROM model_releases d LEFT JOIN runs r ON r.id=d.run_id
            WHERE d.symbol=? AND d.decided_at<=? ORDER BY d.id DESC''',(symbol,until)):
        if row['horizon'] in decisions:
            continue
        decisions[row['horizon']]=None
        if row['action']!='promote' or not row['result']:
            continue
        result=json.loads(row['result'])
        try:
            components=(forward_qualification(connection,result,row['model'],row['decided_at']) if require_forward
                        else qualification(result,row['model']))
        except ValueError:
            continue
        decisions[row['horizon']]=dict(id=row['id'],run_id=row['run_id'],model=row['model'],
                                      mode=result['mode'],components=components,recipe=result.get('recipe'),
                                      training_end=result.get('training_end'),cohort=result.get('cohort'))
    return {str(h):decision for h,decision in decisions.items() if decision}
