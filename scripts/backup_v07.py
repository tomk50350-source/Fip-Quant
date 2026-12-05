"""Create an offline SQLite backup before applying the additive V0.7 schema."""
import argparse
import sqlite3
from pathlib import Path

def main():
    p=argparse.ArgumentParser()
    p.add_argument('database',type=Path)
    p.add_argument('backup',type=Path)
    args=p.parse_args()
    source=args.database.resolve()
    target=args.backup.resolve()
    if not source.is_file() or target.exists() or source==target:
        p.error('Source must exist; backup must be a new separate file.')
    target.parent.mkdir(parents=True,exist_ok=True)
    # Exclusive creation avoids overwriting a previous backup.
    target.touch(exist_ok=False)
    try:
        with sqlite3.connect(source.as_uri()+'?mode=ro',uri=True) as src, sqlite3.connect(target) as dst:
            src.backup(dst)
            if dst.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                raise RuntimeError('Backup integrity check failed')
        print('Backup verified:',target)
    except Exception:
        target.unlink(missing_ok=True)
        raise

if __name__=='__main__':
    main()
