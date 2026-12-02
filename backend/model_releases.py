"""Append-only release decisions backed by immutable research runs."""
import json
import math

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


def decide(connection,symbol,horizon,when,action,reason,run_id=None,model=None):
    if horizon not in HORIZONS or not reason.strip():
        raise ValueError('请选择支持的周期并填写发布或回滚原因。')
    if action=='promote':
        row=connection.execute('SELECT result FROM runs WHERE id=? AND symbol=? AND horizon=?',
                               (run_id,symbol,horizon)).fetchone()
        if not row:
            raise ValueError('当前股票和周期下找不到该实验。')
        qualification(json.loads(row['result']),model)
    elif action=='rollback':
        run_id=model=None
    else:
        raise ValueError('未知发布动作。')
    identifier=connection.execute('''INSERT INTO model_releases(symbol,horizon,decided_at,action,run_id,model,reason)
        VALUES(?,?,?,?,?,?,?)''',(symbol,horizon,when,action,run_id,model,reason.strip())).lastrowid
    return dict(connection.execute('SELECT * FROM model_releases WHERE id=?',(identifier,)).fetchone())


def select_releases(connection,symbol,until):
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
            components=qualification(result,row['model'])
        except ValueError:
            continue
        decisions[row['horizon']]=dict(id=row['id'],run_id=row['run_id'],model=row['model'],
                                      mode=result['mode'],components=components)
    return {str(h):decision for h,decision in decisions.items() if decision}
