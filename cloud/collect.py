"""Yanyu public library. Only public source records, no local account or database."""
from pathlib import Path
from datetime import date, datetime, timezone, timedelta
from hashlib import sha256
import argparse, json, os, re, shutil, time
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

CC='https://creativecommons.org/licenses/by/4.0/'
DATA='https://pmc-oa-opendata.s3.amazonaws.com/'
API='https://www.ebi.ac.uk/europepmc/webservices/rest/search?'
UID=re.compile('w[0-9a-f]{24}')
PM=re.compile(r'PMC\d+')
DOI=re.compile(r'10\.\d{4,9}/[a-z0-9()/_:;.+-]+')
FIELDS='id original year date category kind source doi url journal author issns version lang'.split()

def encode(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':')).encode()

def save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.part')
    tmp.write_bytes(encode(value))
    os.replace(tmp,path)

def get(url):
    req=Request(url,headers={'User-Agent':'YanyuReader/1.0 (+https://github.com/Eren-D-Yaeger/yanyu-reader)'})
    with urlopen(req,timeout=17) as r:
        return r.read()

def recent(today,fetch=get,*,deposited=False):
    query='LICENSE:"cc by" AND HAS_PDF:Y AND IN_PMC:Y AND HAS_DOI:Y AND FIRST_PDATE:[%s TO %s] SORT_DATE:y'%(today-timedelta(days=45), today)
    options=dict(query=query,format='json',pageSize=160)
    if deposited:
        # A paper may enter the OA archive months after first publication.
        options.update(query=('LICENSE:"cc by" AND HAS_PDF:Y AND IN_PMC:Y AND HAS_DOI:Y '
            'AND FT_CDATE:[%s TO %s] AND FIRST_PDATE:[%s TO %s]')%(
            today-timedelta(days=7),today,today-timedelta(days=150),today),sort='FT_CDATE_D desc',pageSize=80)
    data=json.loads(fetch(API+urlencode(options)))
    for item in data['resultList']['result']:
        pm=item.get('pmcid','')
        doi=item.get('doi','').lower()
        when=item.get('firstPublicationDate','')
        if not PM.fullmatch(pm) or not DOI.fullmatch(doi) or not re.fullmatch(r'\d{4}-\d\d-\d\d',when) or when>str(today):continue
        title=re.sub('<[^>]*>','',item.get('title','')).strip().rstrip('.')
        if not 13<=len(title)<=600 or not item.get('authorString') or 'retract' in title.lower():continue
        yield dict(id='w'+sha256(('doi:'+doi).encode()).hexdigest()[:24],original=title,year=int(when[:4]),date=when,
              category='综合研究',kind='期刊论文',source='Europe PMC',doi=doi,url='https://pmc.ncbi.nlm.nih.gov/articles/'+pm+'/',
              journal=item.get('journalTitle') or 'Europe PMC',author=item['authorString'][:190],
              issns=re.findall(r'\d{4}-\d{3}[0-9X]',item.get('journalIssn') or ''),version='',lang='')

def pmid(row):
    m=re.fullmatch(r'https://pmc\.ncbi\.nlm\.nih\.gov/articles/(PMC\d+)/?',row['url'])
    return m[1] if m else ''

def article(row,fetch=get):
    pm=pmid(row)
    if not pm or not row.get('doi') or not row.get('author'):return
    base=DATA+pm+'.1/'+pm+'.1.'
    meta=json.loads(fetch(base+'json'))
    if (meta.get('license_code')!='CC BY' or meta.get('is_pmc_openaccess') is not True or
        meta.get('is_retracted') is not False or meta.get('pmcid')!=pm or meta.get('version')!=1 or
        (meta.get('doi') or '').lower()!=row['doi'].lower() or not meta.get('text_url')):return
    doc=ET.fromstring(fetch(base+'xml'))
    rights=doc.find('./front/article-meta/permissions')
    if rights is None:return
    links={v.replace('http://','https://').rstrip('/')+'/' for a in rights.iter() for k,v in a.attrib.items() if k.endswith('href') and 'creativecommons.org/' in v}
    if links!={CC} or not doc.findall('./body//p'):return
    body=fetch(base+'txt').decode('utf8').strip()
    if len(body)<1800 or row['doi'].lower() not in body.lower():return
    parts=[]
    while len(body)>3800:
        k=body.rfind('\n',1500,3800)
        if k<0:k=body.rfind(' ',1500,3800)
        if k<0:k=3800
        parts.append(body[:k].strip())
        body=body[k:].strip()
    if body:parts.append(body)
    key=sha256(encode(parts)).hexdigest()
    note=' '.join(''.join(rights.itertext()).split())
    return dict(text=key,license=CC,credit=note[:1000],file=base+'pdf',parts=len(parts)),parts

def tick(seed,state,batch=20,fetch=get):
    state.mkdir(parents=True,exist_ok=True)
    today=datetime.now(timezone.utc).date()
    index=state/'cloud.json'
    stored=json.loads(index.read_bytes()) if index.exists() else {'records':[]}
    queue=state/'attempts.json'
    attempts=json.loads(queue.read_bytes()) if queue.exists() else {}
    original={r['id']:r for r in seed}
    extra={r['id']:r for r in stored['records']}
    bydoi={r.get('doi','').lower():r for r in [*extra.values(),*seed] if r.get('doi')}
    fresh=[];recently_deposited=[];errors=0;failures=0
    for deposited,group in ((False,fresh),(True,recently_deposited)):
        try:
            for r in recent(today,fetch,deposited=deposited):
                uid=r['id']
                same=bydoi.get(r['doi'])
                if same and (same['id']!=uid or same.get('text') or same.get('remote')):continue
                if extra.get(uid,{}).get('text'):continue
                if any(row.get('doi','').lower()!=r['doi'] for row in (original.get(uid),extra.get(uid)) if row):continue
                bydoi[r['doi']]=r
                group.append(r)
        except Exception as e:
            failures+=1
            print('Europe PMC search failed',deposited,type(e).__name__,flush=True)
    # Reserve work for recent deposits, first publications and the pre-existing queue.
    prior=[r for r in [*seed,*extra.values()] if pmid(r) and r.get('doi') and not r.get('text')]
    prior.sort(key=lambda r:attempts.get(r['id'],''))
    work={}
    def take(group,limit):
        for r in group:
            if len(work)>=limit:break
            uid=r['id']
            if uid in work or extra.get(uid,{}).get('text') or attempts.get(uid,'')>=str(today-timedelta(days=7)):continue
            work[uid]=r
    take(recently_deposited,max(1,batch//3))
    take(fresh,max(1,batch*2//3))
    take(prior,batch)
    take(recently_deposited,batch)
    take(fresh,batch)
    added=0;new=0
    for uid,r in work.items():
        try:
            res=article(r,fetch)
            attempts[uid]=str(today)
            if res:
                info,parts=res
                save(state/'texts'/(info['text']+'.json'),parts)
                # Expose a new title only after its verified text has been written.
                if uid not in original and uid not in extra:new+=1
                extra[uid]={**{k:r[k] for k in FIELDS if k in r},**info}
                added+=1
        except Exception as e:
            errors+=1
            attempts[uid]=str(today-timedelta(days=6))
            print(pmid(r),type(e).__name__,flush=True)
        if fetch is get:time.sleep(.32)
    if not added and (failures==2 or (work and errors==len(work))):
        raise RuntimeError('Sources unavailable. Keep previous snapshot.')
    save(queue,attempts)
    out={'utc':datetime.now(timezone.utc).isoformat(timespec='seconds'),'run':os.getenv('GITHUB_RUN_ID',''),
         'scanned':len(work),'added':added,'new':new,'errors':errors+failures,'records':list(extra.values())}
    save(index,out)
    print({k:v for k,v in out.items() if k!='records'},'stored',len(extra),'texts',sum('text' in r for r in extra.values()),flush=True)
    return out

def stage(root,state,site):
    site.mkdir(parents=True,exist_ok=True)
    for fn in ('index.html','version.json','catalog.json','SOURCES.md','sw.js','icon-192.png','icon-512.png','manifest.webmanifest','.nojekyll'):
        shutil.copyfile(root/fn,site/fn)
    for folder in ['publications','texts','archive']:
        if (root/folder).is_dir():shutil.copytree(root/folder,site/folder,dirs_exist_ok=True)
    (site/'texts').mkdir(exist_ok=True)
    doc=json.loads((state/'cloud.json').read_bytes())
    for row in doc['records']:
        if not UID.fullmatch(row['id']) or not pmid(row):raise ValueError('foreign record')
        if not row.get('text'):continue
        key=row['text']
        if not re.fullmatch('[0-9a-f]{64}',key) or row['license']!=CC:raise ValueError('invalid license or digest')
        fn=key+'.json'
        src=state/'texts'/fn
        if sha256(src.read_bytes()).hexdigest()!=key:raise ValueError('text checksum')
        shutil.copyfile(src,site/'texts'/fn)
    save(site/'cloud.json',doc)

if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('--state',type=Path,required=True)
    cli.add_argument('--root',type=Path,default=Path.cwd())
    cli.add_argument('--output',type=Path)
    cli.add_argument('--batch',type=int,default=20)
    cli.add_argument('--stage-only',action='store_true')
    args=cli.parse_args()
    if not args.stage_only:tick(json.loads((args.root/'catalog.json').read_bytes()),args.state,args.batch)
    if args.output:stage(args.root,args.state,args.output)
