"""Refresh public metadata only. Serve existing licensed copies without refetching them."""
from pathlib import Path
from html import unescape
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import argparse, base64, json, os, re, shutil, time
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

CC='https://creativecommons.org/licenses/by/4.0/'
API='https://www.ebi.ac.uk/europepmc/webservices/rest/search?'
UID=re.compile('w[0-9a-f]{24}')
PM=re.compile(r'PMC\d+')
DOI=re.compile(r'10\.\d{4,9}/[a-z0-9()/_:;.+-]+')
FIELDS='id original year date category kind source doi url journal author issns version lang abstract live'.split()

def encode(value):
    return json.dumps(value,ensure_ascii=False,separators=(',',':')).encode()

def save(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.part')
    tmp.write_bytes(encode(value))
    os.replace(tmp,path)

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None

def get(url):
    # Never follow a PDF, publisher link, XML endpoint or redirect from search.
    if not url.startswith(API):raise ValueError('only Europe PMC metadata search is permitted')
    req=Request(url,headers={'Accept':'application/json',
        'User-Agent':'YanyuReader/1.0 (+https://github.com/Eren-D-Yaeger/yanyu-reader)'})
    with build_opener(NoRedirect).open(req,timeout=25) as r:
        if r.headers.get_content_type()!='application/json':raise ValueError('expected search metadata')
        return r.read()

def plain(value):
    if not isinstance(value,str):return ''
    text=unescape(value)
    text=re.sub(r'</?(?:h[1-6]|br|p|div|section|title)\b[^>]*>', ' ',text,flags=re.I)
    return ' '.join(re.sub(r'</?[a-zA-Z][\w:.-]*(?:\s[^<>]*)?/?>','',text).split())

def recent(today,fetch=get,*,deposited=False,terms=()):
    query='LICENSE:"cc by" AND HAS_PDF:Y AND IN_PMC:Y AND HAS_DOI:Y AND FIRST_PDATE:[%s TO %s] SORT_DATE:y'%(today-timedelta(days=45), today)
    options=dict(query=query,format='json',resultType='core',pageSize=160)
    if deposited:
        # A paper may enter the OA archive months after first publication.
        options.update(query=('LICENSE:"cc by" AND HAS_PDF:Y AND IN_PMC:Y AND HAS_DOI:Y '
            'AND FT_CDATE:[%s TO %s] AND FIRST_PDATE:[%s TO %s]')%(
            today-timedelta(days=7),today,today-timedelta(days=150),today),sort='FT_CDATE_D desc',pageSize=80)
    if terms:
        title_clause=' OR '.join('TITLE:"'+term+'"' for term in terms)
        options.update(query=('LICENSE:"cc by" AND HAS_PDF:Y AND IN_PMC:Y AND HAS_DOI:Y '
            'AND FIRST_PDATE:[%s TO %s] AND (%s) SORT_DATE:y')%(
            today-timedelta(days=730),today,title_clause),pageSize=32)
    data=json.loads(fetch(API+urlencode(options)))
    for item in data['resultList']['result']:
        if not isinstance(item,dict):continue
        pm=plain(item.get('pmcid'))
        doi=plain(item.get('doi')).lower()
        when=plain(item.get('firstPublicationDate'))
        if not PM.fullmatch(pm) or not DOI.fullmatch(doi) or not re.fullmatch(r'\d{4}-\d\d-\d\d',when) or when>str(today):continue
        title=plain(item.get('title')).rstrip('.')
        author=plain(item.get('authorString'))
        # "core" contains a nested journal, abstract and publication-type list.
        types=(item.get('pubTypeList') or {}).get('pubType',[])
        types=' '.join([plain(item.get('pubType')),*(plain(t) for t in types)])
        if item.get('isRetracted') in ('Y',True) or re.search(
            r'\b(?:retraction|retracted publication|published erratum|editorial|withdrawn)\b',types,re.I):continue
        if re.match(r'^(?:editorial(?: note)?|correction|erratum|corrigendum|addendum|withdrawn|'
                    r'expression of concern|publisher.s note|author correction|publisher correction)'
                    r'(?:\s*[:–—-]|\s+(?:to|for)\s+|$)',title,re.I):continue
        if not 13<=len(title)<=600 or not author or 'retract' in title.lower():continue
        if terms and not any(' '+term+' ' in title_words(title) for term in terms):continue
        journal=(item.get('journalInfo') or {}).get('journal') or {}
        codes=[journal.get('issn'),journal.get('essn'),item.get('journalIssn')]
        issns=list(dict.fromkeys(re.findall(r'\d{4}-\d{3}[0-9X]', ' '.join(map(plain,codes)))))
        row=dict(id='w'+sha256(('doi:'+doi).encode()).hexdigest()[:24],original=title,year=int(when[:4]),date=when,
            category='综合研究',kind='期刊论文',source='Europe PMC',doi=doi,url='https://pmc.ncbi.nlm.nih.gov/articles/'+pm+'/',
            journal=plain(journal.get('title') or item.get('journalTitle')) or 'Europe PMC',author=author[:190],
            issns=issns,version='',lang=plain(item.get('language'))[:24])
        # A free-to-read page alone does not indicate a reusable abstract or
        # a confirmed body. The reader rechecks the DOI and licence on click.
        if (item.get('isOpenAccess')=='Y' and plain(item.get('license')).lower()=='cc by'
                and item.get('inEPMC')!='N'):
            row['live']=pm
            abstract=plain(item.get('abstractText'))
            if abstract:row['abstract']=abstract[:12000]
        yield row

def pmid(row):
    m=re.fullmatch(r'https://pmc\.ncbi\.nlm\.nih\.gov/articles/(PMC\d+)/?',row.get('url',''))
    return m[1] if m else ''

def published_ids(root):
    with (root/'index.html').open(encoding='utf8') as f:
        head=f.read(4096)
    m=re.search(r'name="yanyu-publications" content="([a-z0-9,]+)"',head)
    return set(m[1].split(',')) if m else set()

def published_groups(root):
    # This is the same public vocabulary the reader ships. Read literals only,
    # never execute reader code or base the refresh on a user's search history.
    page=(root/'index.html').read_text('utf8')
    data=re.search(r'const fieldTerms=\x60([^\x60]+)\x60',page)
    if not data:
        print('No public subject index. Continuing regular collection.',flush=True)
        return {}
    groups={}
    for line in data[1].splitlines():
        name,sep,raw=line.partition('|')
        if not sep:continue
        terms=[s.strip().lower() for s in re.split('[,=]',raw)]
        words=dict.fromkeys(s for s in terms if re.fullmatch(r'[a-z][a-z0-9 ]{1,60}',s))
        if words:groups[name]=tuple(words)
    return groups

def title_words(title):
    return ' '+re.sub(r'[^a-z0-9]+',' ',title.lower()).strip()+' '

def coverage_gaps(rows,groups,curated):
    # A subject can now be covered by an abstract without hosting a paper.
    texts={(r.get('doi') or r.get('text') or r['id']):title_words(r['original']) for r in rows
           if (r.get('abstract') or r.get('text')) and r['id'] not in curated and not r.get('remote')}
    sparse=[]
    for name,terms in groups.items():
        needles=[' '+t+' ' for t in terms]
        count=0
        for title in texts.values():
            if any(t in title for t in needles):count+=1
            if count>=3:break
        specific=[t for t in terms if ' ' in t]
        query=specific if len(specific)>=3 else [t for t in terms if len(t)>3]
        if count<3 and query:sparse.append((count,name,tuple(query[:10])))
    return sorted(sparse)

def tick(seed,state,batch=20,fetch=get,curated=(),groups=None):
    state.mkdir(parents=True,exist_ok=True)
    today=datetime.now(timezone.utc).date()
    index=state/'cloud.json'
    stored=json.loads(index.read_bytes()) if index.exists() else {'records':[]}
    original={r['id']:r for r in seed}
    extra={r['id']:r for r in stored['records']}
    bydoi={r['doi'].lower():r['id'] for r in [*extra.values(),*seed] if r.get('doi')}
    fresh=[];recently_deposited=[];errors=0;failures=0
    def discover(group,**options):
        for r in recent(today,fetch,**options):
            uid=r['id']
            if uid in curated or bydoi.get(r['doi'],uid)!=uid:continue
            old=[d[uid] for d in (original,extra) if uid in d]
            if any(row.get('doi','').lower()!=r['doi'] or pmid(row)!=pmid(r) for row in old):continue
            if old:
                # Never replace a published body, title, attribution or identifier.
                # Old jobs' retry dates concern full text and must not delay indexing.
                if not (r.get('abstract') and not any(x.get('abstract') for x in old)) and not (
                    r.get('live') and not any(x.get('live') or x.get('text') or x.get('remote') for x in old)):continue
            group.append(r)
    for deposited,group in ((False,fresh),(True,recently_deposited)):
        try:
            discover(group,deposited=deposited)
        except Exception as e:
            failures+=1
            print('Europe PMC search failed',deposited,type(e).__name__,flush=True)
    work={}
    def take(group,limit):
        for r in group:
            if len(work)>=limit:break
            if r['id'] not in work:work[r['id']]=r
    # Fill gaps within the usual batch. Keep at least half the slots for
    # first publications and new deposits.
    if groups and batch>=4:
        gaps=coverage_gaps({**original,**extra}.values(),groups,curated)
        lanes=[]
        # Rotate peers so an empty source does not strand other subjects.
        rotation=today.toordinal()
        gaps.sort(key=lambda g:(g[0],sha256(encode([rotation,g[1]])).digest()))
        for count,name,terms in gaps[:min(4,batch//2)]:
            rows=[]
            try:
                discover(rows,terms=terms)
                lanes.append((3-count,rows))
                print('Topic',name,'indexed',count,'candidates',len(rows),flush=True)
            except Exception as e:
                errors+=1
                print('Topic query failed',name,type(e).__name__,flush=True)
            if fetch is get:time.sleep(.32)
        for turn in range(3):
            for missing,rows in lanes:
                if turn<missing:take(rows,min(len(work)+1,batch//2))
    regular=batch-len(work)
    offset=len(work)
    take(recently_deposited,offset+max(1,regular//3))
    take(fresh,batch)
    take(recently_deposited,batch)
    if failures==2 and not work:
        raise RuntimeError('Sources unavailable. Keep previous snapshot.')
    new=updated=abstracts=0
    for uid,r in work.items():
        old=extra.get(uid) or original.get(uid)
        if old:
            row=extra.get(uid) or {k:old[k] for k in FIELDS if k in old}
            if not (old.get('text') or old.get('remote')) and r.get('live'):row['live']=r['live']
            updated+=1
        else:
            row=r
            new+=1
        if r.get('abstract') and not (old and old.get('abstract')):
            row['abstract']=r['abstract']
            abstracts+=1
        extra[uid]=row
    # "added" is the existing full-text counter. Keep it distinct from new titles.
    out={'utc':datetime.now(timezone.utc).isoformat(timespec='seconds'),'run':os.getenv('GITHUB_RUN_ID',''),
         'mode':'metadata-only','scanned':len(work),'added':0,'new':new,'updated':updated,
         'abstracts':abstracts,'errors':errors+failures,'records':list(extra.values())}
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

def section_index(site,parts):
    # One short opening group, then larger contiguous groups. A section,
    # paragraph and its citation offsets always remain intact.
    if len(parts)<2:return []
    chunks=[]
    first=0
    n=0
    for i,part in enumerate(parts):
        size=len(part.encode('utf8'))
        if i>first and n+size>(48*1024 if first else 12*1024):
            chunks.append((first,i))
            first=i
            n=0
        n+=size
    if not chunks:return []
    chunks.append((first,len(parts)))
    index=[]
    for begin,end in chunks:
        data=encode(parts[begin:end])
        digest=sha256(data).hexdigest()
        path=site/'sections'/(digest+'.json')
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(data)
        index.append([begin,end,digest])
    return index

def publish_cards(site,seed,extra,curated=()):
    # Merge with the same precedence as the public client. Derived files go to
    # the Pages artifact only, never the owner's database or the state branch.
    merged={r['id']:r for r in seed}
    for row in extra:
        old=merged.get(row['id'])
        if not old or (not old.get('text') and not old.get('remote') and row.get('text') and row.get('doi')==old.get('doi')):
            merged[row['id']]=row
    counts={'curated':len(curated),'text':0,'pdf':0,'remote':0,'onDemand':0,'guided':0,'points':0}
    for uid,row in merged.items():
        if not UID.fullmatch(uid):raise ValueError('foreign card')
        if uid in curated:
            save(site/'cards'/(uid+'.json'),dict(paper={k:row[k] for k in FIELDS if k in row},spots=[]))
            continue
        if not (row.get('text') or row.get('remote') or row.get('live')):continue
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
            if len(raw)>64*1024 and len(parts)>1:
                card['sections']=section_index(site,parts)
                # Publish the same map on the lightweight card and the
                # fallback catalogue. Never write it back to cloud-data.
                row['sections']=card['sections']
            counts['text']+=1
            counts['guided']+=bool(card['spots'])
            counts['points']+=len(card['spots'])
        elif row.get('archive') or row.get('remote'):
            counts['pdf' if row.get('archive') else 'remote']+=1
        else:
            counts['onDemand']+=1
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
    byid={r['id']:r for r in seed}
    changed=False
    for row in doc['records']:
        if not UID.fullmatch(row['id']) or not pmid(row):raise ValueError('foreign record')
        if 'live' in row and row['live']!=pmid(row):raise ValueError('invalid article reference')
        # Older clients prefer catalog.json over extra rows without a body.
        # Merge missing metadata in the artifact only, keeping the seed immutable.
        old=byid.get(row['id'])
        if old and old.get('doi','').lower()==row.get('doi','').lower() and pmid(old)==pmid(row):
            for k in ('abstract','live'):
                if k=='live' and (old.get('text') or old.get('remote')):continue
                if row.get(k) and not old.get(k):
                    old[k]=row[k]
                    changed=True
        if not row.get('text'):continue
        key=row['text']
        if not re.fullmatch('[0-9a-f]{64}',key) or row['license']!=CC:raise ValueError('invalid license or digest')
        fn=key+'.json'
        src=state/'texts'/fn
        if sha256(src.read_bytes()).hexdigest()!=key:raise ValueError('text checksum')
        shutil.copyfile(src,site/'texts'/fn)
    publish_cards(site,seed,doc['records'],curated)
    if changed or any('sections' in r for r in seed):save(site/'catalog.json',seed)
    save(site/'cloud.json',doc)
    # Keep the version endpoint fresh even for a data-only scheduled run.
    # The reading shell and its offline cache need no rebuild for new papers.
    if doc.get('utc'):
        version=json.loads((site/'version.json').read_bytes())
        save(site/'version.json',dict(version,library=doc['utc']))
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
    if not args.stage_only:tick(json.loads((args.root/'catalog.json').read_bytes()),args.state,args.batch,curated=published_ids(args.root),groups=published_groups(args.root))
    if args.output:stage(args.root,args.state,args.output)
