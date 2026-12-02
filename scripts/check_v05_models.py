"""Compare V0.5 against immutable V0.4 runs in a separate acceptance database."""
import argparse
import json
import os
import sys
from pathlib import Path


def log(label, data):
    print(label, json.dumps(data, ensure_ascii=True, sort_keys=True), flush=True)


def compact(result):
    fields = ('run_id','version','mode','status','windows','data_hash','benchmark_hash','research_hash',
              'feature_coverage','benchmark_quality','risk_candidate','improvement','calibration_losses')
    snapshot = result['snapshot'] or {}
    return {**{key:result[key] for key in fields if key in result},
            'price_gate':snapshot.get('price_gate'),'probability_gate':snapshot.get('probability_gate'),
            'metrics':result['metrics']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('acceptance_db', type=Path, help='Copy containing real V0.4 runs and V0.5 source observations')
    path = parser.parse_args().acceptance_db.resolve(strict=True)
    if path.name=='fip.sqlite3':
        parser.error('Use a separate acceptance database.')
    os.environ['FIP_DB'] = str(path)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from backend.app import db, run_result, snapshot_row
    from backend.market import utcnow
    from backend.quant import HORIZONS
    from backend.research_data import load_research

    log('START_UTC', utcnow().isoformat())
    for symbol in ('BILI','600487.SH'):
        with db() as conn:
            previous = {row['horizon']:dict(row) for row in conn.execute('''SELECT * FROM runs WHERE symbol=?
                AND json_extract(result,'$.version')='1.0.3-pit' AND json_extract(result,'$.mode') IS NULL''',(symbol,))}
        if set(previous)!=set(HORIZONS):
            raise SystemExit(f'V0.4 baseline missing for {symbol}')
        for horizon in HORIZONS:
            old=previous[horizon]
            with db() as conn:
                primary=snapshot_row(conn,symbol,'primary',old['snapshot'])
                benchmark=snapshot_row(conn,symbol,'benchmark',old['bm'])
                materials={mode:load_research(conn,symbol,json.loads(primary['bars']),mode)
                           for mode in ('no-ai','reconstructed','verified-ai')}
            log('V04_CORE',dict(symbol=symbol,horizon=horizon,**compact(json.loads(old['result']))))
            for mode in ('core','no-ai','reconstructed','verified-ai'):
                material=materials.get(mode)
                if material and horizon==1:
                    log('INPUTS',dict(symbol=symbol,mode=mode,market=primary['hash'],benchmark=benchmark['hash'],
                                      coverage=material['coverage'],fingerprint=material['fingerprint'],
                                      peers=material['manifest']['peers'],filings=len(material['manifest']['filings']),
                                      events=len(material['manifest']['events']),reviews=len(material['manifest']['reviews'])))
                try:
                    run=run_result(symbol,horizon,primary,benchmark,material)
                except ValueError as error:
                    if mode!='verified-ai':
                        raise
                    log('REJECTED',dict(symbol=symbol,horizon=horizon,mode=mode,reason=str(error)))
                    continue
                with db() as conn:
                    result=json.loads(conn.execute('SELECT result FROM runs WHERE id=?',(run['run_id'],)).fetchone()[0])
                log('V05_'+mode.upper().replace('-','_'),dict(symbol=symbol,horizon=horizon,**compact(result)))
    log('END_UTC', utcnow().isoformat())


if __name__=='__main__':
    main()
