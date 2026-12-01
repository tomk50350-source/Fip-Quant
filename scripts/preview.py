"""Development runner for the managed cloud-browser preview."""
import argparse, os, sys
from pathlib import Path
root=Path(__file__).resolve().parents[1]
vendor=root/'.vendor'/'lib'/('python%d.%d'%sys.version_info[:2])/'site-packages'
if vendor.is_dir(): sys.path.append(str(vendor))
sys.path.insert(0,str(root))
import uvicorn
parser=argparse.ArgumentParser()
parser.add_argument('--host',choices=['127.0.0.1'],default='127.0.0.1')
parser.add_argument('--port',type=int,default=4173)
parser.add_argument('--strictPort',action='store_true')
args=parser.parse_args()
uvicorn.run('backend.app:app',host=args.host,port=args.port,proxy_headers=False)
