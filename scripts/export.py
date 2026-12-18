"""Read the frozen batch without changing any jobs or votes."""
import re, argparse, subprocess, tempfile, csv, hashlib, json, shutil, sqlite3, sys, time, zipfile
from collections import defaultdict, Counter
from pathlib import Path
from statistics import mean
from datetime import datetime
from PIL import Image

HOME=Path(__file__).resolve().parent
OUT=HOME.parent
PIPE=OUT/"sticker-pipeline"
sys.path.insert(0,str(PIPE))
import stages
RUN=DEST=None
OPTIONS=None

LABEL={"neutral":"中性锚点",**stages.LABELS}
STAGES={"draw":"生成","review":"评审","pick":"择优","prepare":"外观描述","sheet":"拼图"}
OUTCOME={"pass":"通过","fail":"驳回","unsure":"存疑","error":"技术异常","ok":"完成"}
read=lambda p:json.loads(p.read_text('utf8'))
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
def stamp(ns):
    return datetime.fromtimestamp(ns/1e9).strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
def give(src,dst,digest,dims=None):
    path=DEST/dst
    assert sha(src)==digest,(src,digest)
    if dims:
        with Image.open(src) as im:
            assert im.size==dims and im.format=='PNG'
            im.verify()
    path.parent.mkdir(parents=True,exist_ok=True)
    if not path.exists() or sha(path)!=digest:shutil.copyfile(src,path)
    assert sha(path)==digest
    return dst

def get():
    db=sqlite3.connect((RUN/"queue.sqlite3").as_uri()+"?mode=ro",uri=True)
    db.row_factory=sqlite3.Row
    db.execute("BEGIN")
    cfg=json.loads(db.execute('SELECT body FROM config').fetchone()[0])
    assert cfg['max_versions']==5 and cfg["retry_policy"]==stages.RETRY_POLICY and cfg["recipe"]==stages.recipe() and cfg["pack"]==stages.installed()
    jobs={j["id"]:dict(j) for j in db.execute("SELECT * FROM jobs ORDER BY id")}
    votes=defaultdict(list)
    for e in db.execute("SELECT * FROM events WHERE action in ('pass','fail','unsure','selected') ORDER BY seq"):
        d=json.loads(e["data"])
        votes[e["job"]].append(d.get("review",d))
    db.close()
    logs=sorted((json.loads(l) for l in (RUN/"timings.jsonl").read_text("utf8").splitlines() if l.rstrip().endswith('}')),key=lambda a:a["start"])
    for t in logs:t['seconds']=(t['end']-t['start'])/1e9
    return cfg,jobs,votes,logs

def group(logs,stage,is_anchor=None,first=False):
    return [t for t in logs if t['stage']==stage and t['result']!='error' and
        (is_anchor==None or (t['kind']=='neutral')==is_anchor) and (not first or t['rev']==1)]

def export(final=False):
    cfg,jobs,votes,logs=get()
    rec=read(RUN/"sources.json")["records"]
    lock=read(PIPE/"review-lock.json")
    assert list(rec)==list(cfg['people']) and len(rec)>0
    if final:
        assert all(not j['active'] and not j['held'] and j['stage'] in ('approved','fallback','rejected','done') for j in jobs.values())
        assert all(j['rev']<=5 for j in jobs.values())
    io=stages.Stages(RUN,cfg["pack"])
    cards=[]
    DEST.mkdir(exist_ok=True,parents=True)
    for i,(pid,row) in enumerate(rec.items()):
        src=RUN/"items"/pid
        key=pid
        name=OPTIONS.names[i] if OPTIONS.names else pid
        ext='.jpg' if (RUN/'sources'/(pid+'.jpg')).is_file() else '.png'
        source=give(RUN/'sources'/(pid+ext),f'original/{key}{ext}',row['sha256'])
        card=dict(name=name,pid=pid,id=key,original=source,file=row['filename'],tiles={},sheet=None)
        cards.append(card)
        if final:
            give(src/"appearance.json", f"evidence/{pid}/appearance.json",sha(src/"appearance.json"))
        people=[j for j in jobs.values() if j['pid']==pid]
        for kind,label in LABEL.items():
            js=[j for j in people if j['kind']==kind and j['digest']]
            if not js:continue
            chosen=[j for j in js if j["stage"] in ("approved","fallback")]
            assert len(chosen)<=1
            if final:assert chosen
            tile=dict(label=label,versions=[],selected=None,status="评审中")
            card['tiles'][kind]=tile
            for num,j in enumerate(js):
                assert j['rev']==num+1
                if num:
                    v=next(v for v in reversed(votes[js[num-1]['id']]) if 'verdict' in v)
                    assert v['verdict']=='fail' and io.repair(dict(js[num-1],first_prompt=js[0]['prompt']),v)==j['prompt']
                rev=j["rev"]
                path=src/kind/('v'+str(rev))
                meta=read(path/"attempt.json")
                assert meta["source_sha256"]==row["sha256"] and meta["prompt"]==j["prompt"]
                assert meta["revision"]==rev and meta["output_sha256"]==j["digest"]
                assert j["parent_sha"]==meta["anchor_sha256"]
                assert meta['seed']==stages.render_seed(j)
                gen=read(path/'evidence'/kind/'generation.json')
                assert gen["graph"]["11"]["inputs"]["noise_seed"]==meta["seed"]
                assert gen["graph"]["5"]["inputs"]["text"]==j['prompt']
                assert gen["status"]=='success'
                if kind!='neutral':
                    anchor=card['tiles']['neutral']
                    assert anchor['status'] in ('通过','未通过') and meta['reference_sha256']==j['parent_sha'] and anchor['hash']==j['parent_sha'] and anchor['selected']==j['parent_rev']
                    if rev==1:assert j['prompt']==cfg['pack']['expressions']['expressions'][kind]['prompt']
                elif rev==1:
                    assert j['prompt']==cfg['pack']['anchor']['neutral_prompt'].replace("{person}",read(src/"appearance.json")["description"])
                history=[v for v in votes[j["id"]] if "verdict" in v]
                if final:assert history[-1]['verdict']==('pass' if j['stage']=='approved' else 'fail')
                events=[t for t in logs if t['id']==j["id"] and t['stage'] in ("draw","review")]
                draw=sum(t['seconds'] for t in events if t['stage']=='draw')
                review=sum(t['seconds'] for t in events if t['stage']=='review')
                if final:
                    assert [t['seed'] for t in events if t['stage']=='draw' and t['result']=='ok']==[meta['seed']]
                    assert [v['verdict'] for v in history]==[t['result'] for t in events if t['stage']=='review' and t['result']!='error']
                    pr=f"evidence/{pid}/{kind}/v{rev}"
                    give(path/"attempt.json",pr+"/attempt.json",sha(path/"attempt.json"))
                    for part in ("generation","cutout"):
                        give(path/"evidence"/kind/(part+".json"),pr+"/"+part+".json",meta[part+"_evidence_sha256"])
                        assert sha(path/"evidence"/kind/(part+".json"))==meta[part+"_evidence_sha256"]
                link=give(path/(kind+".png"),f'history/{key}/{kind}/v{rev}.png',j['digest'],(768,768))
                tile['versions'].append(dict(rev=rev,src=link,seconds=[draw,review],review=history,
                    prompt=j['prompt'],sha256=j['digest'],seed=meta['seed']))
            if not chosen:continue
            j=chosen[0]
            passed=j['stage']=='approved'
            tile.update(selected=j['rev'],status='通过' if passed else '未通过',hash=j['digest'])
            if not passed:
                sel=RUN/"unpassed"/pid/kind
                pick=read(sel/"selection.json")
                assert len(js)==5 and pick['status']=='未通过' and pick['rev']==j['rev'] and pick['sha256']==j['digest']
                assert sha(sel/pick['image'])==j['digest']
                assert pick['candidates']==list(range(1,6))
                tile['reason']=pick["evidence"]
                give(sel/"selection.json",f"evidence/{pid}/{kind}/selection.json",sha(sel/"selection.json"))
            file=kind+('' if passed else '-未通过')+'.png'
            tile['src']=give(src/kind/('v'+str(j['rev']))/(kind+'.png'),f'stickers/{key}/{file}',j["digest"])
        sheets=[j for j in people if j["stage"]=="done"]
        if sheets:
            assert len(card["tiles"])==16
            fails=[k for k,t in card["tiles"].items() if t["status"]=="未通过"]
            folder=RUN/"unpassed"/pid/"sheet" if fails else RUN/"completed"/pid
            manifest=read(folder/'manifest.json')
            assert manifest['rules']==lock['rules'] and manifest['source_sha256']==row['sha256']
            assert manifest.get('unpassed',[])==fails and manifest['anchor_sha256']==card['tiles']['neutral']['hash']
            give(folder/'manifest.json','manifests/'+key+'.json',sha(folder/'manifest.json'))
            assert manifest['prompts']==stages.fingerprint(cfg['pack'])
            for k,t in manifest['expressions'].items():
                assert t['sha256']==card['tiles'][k]['hash'] and t['version']==card['tiles'][k]['selected']
            assert sheets[0]['digest']==manifest['sheet_sha256']
            name=key+("_含未通过" if fails else "")+".png"
            card['sheet']=give(folder/(pid+'_4x4.png'),'4x4/'+name,sheets[0]['digest'],(2082,2282))
        elif final:
            raise AssertionError("未生成拼图 "+pid)
        card['first']=sum(t['status']=='通过' and t['selected']==1 for k,t in card['tiles'].items() if k!='neutral')
        card['passed']=sum(t['status']=='通过' for k,t in card['tiles'].items() if k!='neutral')
    stat=Counter(x['stage'] for x in jobs.values())
    measures={}
    for name,ls in [('锚点生成',group(logs,'draw',True)),('表情生成',group(logs,'draw',False)),
                    ('锚点评审',group(logs,'review',True)),('表情评审',group(logs,'review',False)),
                    ('评审择优',group(logs,'pick')),('首版表情生成',group(logs,'draw',False,True))]:
        if ls:measures[name]=dict(n=len(ls),mean=mean(t['seconds'] for t in ls),total=sum(t['seconds'] for t in ls))
    start=min(t['start'] for t in logs if t['stage']=='draw')
    elapsed=(max(t['end'] for t in logs)-start)/1e9
    drawn=(max(t['end'] for t in logs if t['stage']=='draw')-start)/1e9
    d=dict(workers=OPTIONS.reviewers,cards=cards,labels=LABEL,metrics=measures,elapsed=elapsed,drawn=drawn,final=final,
           model='FLUX.2 Klein 9B FP8',commit=lock['commit'],batch=read(RUN/"batch.json"))
    print('seconds',round(elapsed,2),'drawn',round(drawn,2),stat)
    print('approved/first',[(a["passed"],a['first']) for a in cards])
    print([(k,v['n'],round(v['mean'],2)) for k,v in measures.items()])
    (DEST/'results.json').write_text(json.dumps(d,ensure_ascii=False,indent=2),'utf8')
    with (DEST/'timing.csv').open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.writer(f)
        w.writerow(["文件","目标","版本","步骤","结果","开始时间（北京时间）","结束时间（北京时间）","耗时（秒）","相对首次出图开始（秒）","工作线程"])
        for t in logs:
            w.writerow([rec[t['pid']]['filename'],LABEL.get(t['kind'],'拼图'),t['rev'],STAGES[t['stage']],OUTCOME[t['result']],stamp(t['wall']),stamp(t['wall_end']),f"{t['seconds']:.4f}",f"{(t['start']-start)/1e9:.4f}",t['thread']])
    if (HOME/'viewer.html').exists():
        tpl=(HOME/'viewer.html').read_text("utf8")
        tpl=tpl.replace('<a href="overview.png">六组总览</a>','<a href="overview.png">总览</a>' if OPTIONS.overview else '')
        (DEST/'index.html').write_text(tpl.replace("/*DATA*/",json.dumps(d,ensure_ascii=False).replace('</','<\\/')),'utf8')
    if final:
        assert all(1<=len(t['versions'])<=5 for card in cards for t in card['tiles'].values())
        assert len(group(logs,'draw'))==sum(len(t['versions']) for card in cards for t in card['tiles'].values())
        assert len(group(logs,"sheet"))==len(cards) and len(group(logs,"draw",False,True))==15*len(cards)
        for f in ("review-lock.json","prompts/installed.json"):
            shutil.copyfile(PIPE/f,DEST/Path(f).name)
        for f in ("timings.jsonl","sources.json","batch.json","launch-ms.txt"):
            if (RUN/f).is_file():shutil.copyfile(RUN/f,DEST/f)
        def dump(name,obj):
            (DEST/name).write_text(json.dumps(obj,ensure_ascii=False,indent=2)+"\n","utf8",newline="\n")
        with sqlite3.connect((RUN/"queue.sqlite3").as_uri()+"?mode=ro",uri=True) as con:
            con.row_factory=sqlite3.Row
            dump("events.json",[dict(e,data=json.loads(e["data"])) for e in con.execute("SELECT * FROM events ORDER BY seq")])
            dump("specs.json",{r["version"]:r["spec"] for r in con.execute("SELECT * FROM specs")})
        dump("recipe.json",cfg["recipe"])
        import report
        report.report()
        if OPTIONS.overview:
            with tempfile.TemporaryDirectory() as tmp:
                for name in ["overview.cjs","test.cjs","check-report.cjs"]:
                    subprocess.run(["node",str(HOME/name),str(DEST)],cwd=tmp,check=True)
        files=sorted(f for f in DEST.rglob("*") if f.is_file() and f.name!="SHA256SUMS")
        (DEST/"SHA256SUMS").write_text("".join(sha(f)+"  "+f.relative_to(DEST).as_posix()+"\n" for f in files),"utf8",newline="\n")
        print("Verified",len(files),"files at",DEST)

def main():
    global OPTIONS, RUN, DEST
    if not __debug__: raise SystemExit("Validation requires normal Python without -O")
    ap=argparse.ArgumentParser(description="Export an external-photo run with frozen provenance, full history and timings.")
    ap.add_argument("batch")
    ap.add_argument("--runs",type=Path,default=PIPE/"runs")
    ap.add_argument("--out",type=Path)
    ap.add_argument("--names",nargs="+")
    ap.add_argument("--reviewers",type=int,required=True)
    ap.add_argument("--overview",action="store_true",help="Render and test the gallery in Chrome using Playwright")
    ap.add_argument("--preview",action="store_true",help="Preview completed images only, without final validation")
    OPTIONS=ap.parse_args()
    if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,35}",OPTIONS.batch):ap.error("invalid batch")
    RUN=(OPTIONS.runs/OPTIONS.batch).resolve()
    DEST=(OPTIONS.out or OUT/"reports"/OPTIONS.batch).resolve()
    if DEST.is_relative_to(RUN) or RUN.is_relative_to(DEST):ap.error("keep source and output separate")
    if DEST.exists() and any(DEST.iterdir()):ap.error("use a fresh export directory")
    if not 1<=OPTIONS.reviewers<=32:ap.error("invalid reviewer count")
    if not (RUN/"sources.json").is_file():ap.error("requires a --files run")
    if OPTIONS.names and len(OPTIONS.names)!=len(read(RUN/"sources.json")["records"]):ap.error("supply one name per file")
    export(not OPTIONS.preview)

if __name__=="__main__":
    sys.modules["export"]=sys.modules[__name__]
    main()
