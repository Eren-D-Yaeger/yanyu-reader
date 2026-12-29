"""Yanyu public library. Only public source records, no local account or database."""
from pathlib import Path
from datetime import date, datetime, timezone, timedelta
from hashlib import sha256
import argparse, base64, json, os, re, shutil, time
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

def published_ids(root):
    with (root/'index.html').open(encoding='utf8') as f:
        head=f.read(4096)
    m=re.search(r'name="yanyu-publications" content="([a-z0-9,]+)"',head)
    return set(m[1].split(',')) if m else set()

def tick(seed,state,batch=20,fetch=get,curated=()):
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
            if uid in curated or uid in work or original.get(uid,{}).get('remote') or extra.get(uid,{}).get('text') or attempts.get(uid,'')>=str(today-timedelta(days=7)):continue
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


# Each short quote belongs to a specific version and one rendered text block.
# Prefer explicit section headings. A heading alone does not establish a finding.
TOPICS = [
    ('结果', r'results?(?: and discussion)?|findings|研究结果|结果(?:与分析)?'),
    ('方法', r'methods?(?: and materials)?|materials? and methods?|methodology|study design|实验方法|材料与方法|研究方法|方法'),
    ('局限', r'(?:strengths and )?limitations?(?: of (?:our|this|the) study)?|study limitations?|局限(?:性)?|研究局限(?:性)?'),
    ('结论', r'conclusions?(?: and (?:future (?:work|directions)|perspectives))?|总结|结论'),
    ('讨论', r'discussion|讨论'),
    ('摘要', r'abstract|摘要'),
    ('引言', r'introduction|background|引言|背景'),
]
HEADINGS = [(name, re.compile(pattern, re.I)) for name,pattern in TOPICS]
END = re.compile(r'^(?:references|bibliography|acknowledg(?:e)?ments?|supplementary material|参考文献|致谢)\s*[:.]?$',re.I)
NUMBER = re.compile(r'^(?:\d+(?:\.\d+)*[.)]?|[IVX]+\.)\s+')
SENTENCE = re.compile(r'(?<!\bDr)(?<!\bMr)(?<!\bMrs)(?<!\bet al)(?<!\be\.g)(?<!\bi\.e)(?<!\bFig)(?<!\bvs)\.(?=\s+[A-Z]|$)|[。！？!?](?=\s|$|[\u3400-\u9fff])')
SKIP = re.compile(r'^(?:fig(?:ure)?\.?\s*\d|table\s*\d|©|https?://|doi:|supplementary|[A-Z][a-z]+,\s+[A-Z]\.)',re.I)

GENERIC = re.compile(r'^(?:(?:this|our|the) study (?:has|had) (?:several|some|a few|multiple) (?:strengths|limitations?)|(?:several|some|a few) limitations? (?:should|must|need to) be (?:acknowledged|noted|considered)|(?:these|our|the) (?:results|findings) have (?:several|some|important) implications)\.$',re.I)

def reading_points(parts):
    hits={}
    pending=None
    for i,part in enumerate(parts):
        blocks=[s.strip() for s in re.split(r'\n\s*\n',part) if s.strip()]
        for line,block in enumerate(blocks):
            for row in block.splitlines(keepends=True):
                title=NUMBER.sub('',row.strip()).rstrip(' :：.').strip()
                if END.fullmatch(title):
                    return pick_points(hits)
                heading=next((k for k,pattern in HEADINGS if pattern.fullmatch(title)),None) if len(title)<66 else None
                if heading:
                    # A word at the end of a wrapped prose line is not a heading.
                    if row.strip().islower() and row.rstrip().endswith('.'):continue
                    # Structured abstract labels are not body section headings.
                    pending=((heading if not row.rstrip().endswith((':','：')) else '摘要'),i,line)
                    continue
                if not pending:continue
                label,src,idx=pending
                if i>src+1 or (i==src and line>idx+4) or (i>src and line>1):
                    pending=None
                    continue
                if not title or len(title)<7 or re.fullmatch(r'[\s\-=*]+',row):continue
                if label in hits:
                    pending=None
                    continue
                if SKIP.search(row.strip()) or '\t' in row:
                    pending=None
                    continue
                # Never join across a page break or paragraph boundary.
                start=block.find(row)
                tail=block[start:].lstrip()
                if len(row.strip())<80 and re.match(r'^\d+(?:\.\d+)*[.\s]',row.strip()):
                    continue
                if len(tail)<38 or not tail[0].isalpha() or not (tail[0].isupper() or '\u3400'<=tail[0]<='\u9fff'):continue
                stop=SENTENCE.search(tail[:300])
                if not stop:continue
                quote=tail[:stop.end()]
                if GENERIC.fullmatch(quote):
                    following=tail[stop.end():].lstrip()
                    stop=SENTENCE.search(following[:300])
                    if not stop:continue
                    quote=following[:stop.end()]
                if len(quote)<38 or re.search(r'[@\t]|https?:|(?:\w-\n)|\b(?:Fig(?:ure)?|Table)\.?\s*\d',quote):continue
                if len(quote.splitlines())>8 or block.count(quote)!=1:continue
                if label=='局限' and re.search(r'^(?:(?:our|this|the) study (?:has|had) (?:several|some|a few|multiple) (?:strengths|limitations)|(?:one|the|a) (?:main |major |key )?strength\b|strengths? of\b)',quote,re.I):
                    continue
                hits[label]=dict(label=label,i=i,line=line,q=quote)
                pending=None
    return pick_points(hits)

def pick_points(hits):
    return [hits[k] for k,_ in TOPICS if k in hits][:3]

def publish_cards(site,seed,extra,curated=()):
    # Merge with the same precedence as the public client. Derived files go to
    # the Pages artifact only, never the owner's database or the state branch.
    merged={r['id']:r for r in seed}
    for row in extra:
        old=merged.get(row['id'])
        if not old or (not old.get('text') and not old.get('remote') and row.get('text') and row.get('doi')==old.get('doi')):
            merged[row['id']]=row
    counts={'curated':len(curated),'text':0,'pdf':0,'remote':0,'guided':0,'points':0}
    for uid,row in merged.items():
        if not UID.fullmatch(uid):raise ValueError('foreign card')
        if uid in curated:
            save(site/'cards'/(uid+'.json'),dict(paper={k:row[k] for k in FIELDS if k in row},spots=[]))
            continue
        if not row.get('text') and not row.get('remote'):continue
        paper={k:row[k] for k in [*FIELDS,'file','pages','remote','archive','text','parts','credit','license'] if k in row}
        card={'paper':paper,'spots':[]}
        if row.get('text') and not row.get('archive'):
            key=row['text']
            if not re.fullmatch('[a-f0-9]{64}',key) or row.get('license') not in (CC,CC.replace('4.0','3.0'),'https://creativecommons.org/publicdomain/zero/1.0/'):
                raise ValueError('invalid text card')
            raw=(site/'texts'/(key+'.json')).read_bytes()
            if sha256(raw).hexdigest()!=key:raise ValueError('card checksum')
            parts=json.loads(raw)
            if len(parts)!=row['parts']:raise ValueError('card length')
            card.update(size=len(raw),spots=reading_points(parts))
            counts['text']+=1
            counts['guided']+=bool(card['spots'])
            counts['points']+=len(card['spots'])
        else:
            counts['pdf' if row.get('archive') else 'remote']+=1
        save(site/'cards'/(uid+'.json'),card)
    save(site/'cards'/'counts.json',counts)
    print('Reading cards',counts,flush=True)
    return counts

def split_reader(html,write_asset):
    """Unpack only the reader's built-in resources for the public edition."""
    def cover(match):
        asset=base64.b64decode(match[1],validate=True)
        if asset[8:12]!=b'WEBP':raise ValueError('invalid cover')
        return 'url('+write_asset(asset,'webp')+')'
    def section(match):
        asset=base64.b64decode(match[2],validate=True)
        if asset[:2]!=b'\x1f\x8b':raise ValueError('invalid section')
        path=write_asset(asset,'bin')
        sri=base64.b64encode(sha256(asset).digest()).decode('ascii')
        return f'<script id="yx-{match[1]}" type="application/octet-stream" data-src="{path}" data-integrity="sha256-{sri}"></script>'
    html=re.sub(r'url\(data:image/webp;base64,([A-Za-z0-9+/=]+)\)',cover,html)
    return re.sub(r'<script id="yx-([a-z0-9]+)" type="application/octet-stream">([A-Za-z0-9+/=]+)</script>',section,html)

def reader_shell(root,site):
    media=site/'media'
    media.mkdir(exist_ok=True)
    def write_asset(data,ext):
        path=media/(sha256(data).hexdigest()+'.'+ext)
        path.write_bytes(data)
        return 'media/'+path.name
    html=split_reader((root/'index.html').read_text('utf8'),write_asset)
    (site/'index.html').write_text(html,encoding='utf8')
    print('Public reader HTML bytes',len(html.encode()),flush=True)

def stage(root,state,site):
    site.mkdir(parents=True,exist_ok=True)
    reader_shell(root,site)
    for fn in ('version.json','catalog.json','SOURCES.md','sw.js','icon-192.png','icon-512.png','manifest.webmanifest','.nojekyll'):
        shutil.copyfile(root/fn,site/fn)
    seed=json.loads((site/'catalog.json').read_bytes())
    curated=published_ids(root)
    # Use the release manifest even when staging in a checkout that contains
    # personal work in progress. Unlisted files never enter the Pages artifact.
    for folder in ('publications','texts','archive'):(site/folder).mkdir(exist_ok=True)
    originals=list((root/'publications').glob('PMC*.1.pdf'))
    if len(originals)!=len(curated):raise ValueError('curated PDF count')
    for src in originals:
        if not re.fullmatch(r'PMC\d+\.1\.pdf',src.name):raise ValueError('publication name')
        shutil.copyfile(src,site/'publications'/src.name)
    for row in seed:
        for field,folder,suffix in [('text','texts','.json'),('archive','archive','.pdf')]:
            if field not in row:continue
            key=row[field]
            if not re.fullmatch('[a-f0-9]{64}',key) or not row.get('author') or row.get('license') not in (
                CC,CC.replace('4.0','3.0'),'https://creativecommons.org/publicdomain/zero/1.0/'):
                raise ValueError('release metadata')
            src=root/folder/(key+suffix)
            if sha256(src.read_bytes()).hexdigest()!=key:raise ValueError('release checksum')
            shutil.copyfile(src,site/folder/src.name)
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
    # Keep the version endpoint fresh even for a data-only scheduled run.
    # The reading shell and its offline cache need no rebuild for new papers.
    if doc.get('utc'):
        version=json.loads((site/'version.json').read_bytes())
        save(site/'version.json',dict(version,library=doc['utc']))
    publish_cards(site,seed,doc['records'],curated)
    deployed=sum(p.stat().st_size for p in site.rglob('*') if p.is_file())
    print('Published bytes',deployed,'near Pages capacity' if deployed>850000000 else '',flush=True)

if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('--state',type=Path,required=True)
    cli.add_argument('--root',type=Path,default=Path.cwd())
    cli.add_argument('--output',type=Path)
    cli.add_argument('--batch',type=int,default=20)
    cli.add_argument('--stage-only',action='store_true')
    args=cli.parse_args()
    if not args.stage_only:tick(json.loads((args.root/'catalog.json').read_bytes()),args.state,args.batch,curated=published_ids(args.root))
    if args.output:stage(args.root,args.state,args.output)
