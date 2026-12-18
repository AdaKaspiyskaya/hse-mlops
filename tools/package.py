"""Package the reproducible project, excluding local credentials and caches."""
import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
OUTPUT=ROOT.parent/'Tsvetkova_Daria_MLOps_HW3.zip'
required=['reports/REPORT.md','reports/RESULTS.md','reports/comparison.json','reports/human_audit.json',
          'reports/quota_probe.json','reports/persistence_probe.json','reports/clean_clone.json',
          'reports/clean-clone-tests.xml','reports/traces/index.json','SOURCE_VERSION.txt','repository.bundle']
assert all((ROOT/name).is_file() for name in required), "Submission evidence missing"
assert '_RESULTS_PENDING' not in (ROOT/'reports/RESULTS.md').read_text(encoding='utf-8'), "Unfinished report"
files=[]
for name in ['app','configs','data','tests','tools','reports']:
    files += [p for p in (ROOT/name).rglob('*') if p.is_file() and not any(
        part in {'__pycache__','.pytest_cache','.venv','.git'} for part in p.relative_to(ROOT).parts)]
for name in ['.dockerignore','.env.example','.gitignore','.gitattributes','ASSIGNMENT.md','README.md','README_SOLUTION.md',
             'DEMO.md','IMPLEMENTATION_PLAN.md','Dockerfile','docker-compose.yaml','Makefile','pytest.ini',
             'requirements.txt','requirements.lock.txt','SOURCE_VERSION.txt','repository.bundle',
             'certs/russian_trusted_root_ca_pem.crt']:
    p=ROOT/name
    if p.exists(): files.append(p)
secrets=[]
for line in (ROOT/'.env').read_text(encoding='utf-8').splitlines():
    if '=' not in line or line.lstrip().startswith('#'): continue
    key,value=line.split('=',1);value=value.strip().strip('"').strip("'")
    if (key in {'GIGACHAT_CREDENTIALS','LLM_API_KEY','ADMIN_TOKEN','POSTGRES_PASSWORD'} or key.startswith('TOKEN_')) and len(value)>=12:
        secrets.append(value.encode())
manifest={'files':[]}
manifest['commit']=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
with zipfile.ZipFile(OUTPUT,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as archive:
    for path in sorted(set(files)):
        data=path.read_bytes()
        if any(secret in data for secret in secrets):
            raise SystemExit('Local credential detected in '+str(path.relative_to(ROOT)))
        rel=path.relative_to(ROOT).as_posix()
        archive.writestr('mlops-hw-3-base/'+rel,data)
        manifest['files'].append({'path':rel,'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()})
    archive.writestr('mlops-hw-3-base/PACKAGE_MANIFEST.json',json.dumps(manifest,ensure_ascii=False,indent=2))
with zipfile.ZipFile(OUTPUT) as archive:
    assert archive.testzip() is None
    assert not any('/.git/' in n or n.endswith('/.env') or '/__pycache__/' in n for n in archive.namelist())
print('Created',OUTPUT)
print('Files:',len(manifest['files']),'archive bytes:',OUTPUT.stat().st_size)
print('Local credential scan passed; .env, .git and caches excluded.')
