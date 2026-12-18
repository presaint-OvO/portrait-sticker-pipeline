"""Offline archive check. Only the Python standard library is required."""
from pathlib import Path
from hashlib import sha256
import argparse, json, sys

def check(ok, name):
    if not ok:
        raise ValueError("Verification failed: "+str(name))
def digest(file):
    return sha256(file.read_bytes()).hexdigest()
def read(f):
    return json.loads(f.read_text("utf-8-sig"))
def verify(root):
    hashes={}
    for line in (root/'SHA256SUMS').read_text('utf8').splitlines():
        expected, name=line.split("  ",1)
        f=(root/name).resolve()
        check(f.is_relative_to(root) and name not in hashes,name)
        hashes[name]=expected
        check(digest(f)==expected,name)
    actual={p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file() and p.name!='SHA256SUMS'}
    check(set(hashes)==actual,"not all artifacts accounted for")
    result=read(root/'results.json')
    perf=read(root/'performance.json')
    pack=read(root/'installed.json')
    batch=read(root/'batch.json')
    check(result['final'] and batch==result['batch'],"incomplete batch")
    got=sha256(json.dumps(pack,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    check(got==batch['prompts'],"prompt pack")
    check(len(result['cards'])==len(batch['people']),"people")
    draws=success=miss=0
    for card in result["cards"]:
        pid=card["pid"]
        check(hashes[card['original']]==batch["people"][pid],pid)
        manifest=read(root/'manifests'/(pid+'.json'))
        check(hashes[card['sheet']]==manifest['sheet_sha256'],pid)
        anchor=card['tiles']['neutral']
        check(anchor['hash']==manifest['anchor_sha256'] and anchor['selected']==manifest['anchor_version'],pid)
        check(len(card['tiles'])==16 and len(manifest['expressions'])==15,pid)
        unpassed=[]
        for k,t in card['tiles'].items():
            key=f"{pid}/{k}"
            chosen=t['selected']
            versions=t['versions']
            check(1<=chosen<=len(versions)<=5,key)
            check(hashes[t['src']]==versions[chosen-1]['sha256']==t['hash'],key)
            if k!='neutral':
                check(versions[0]['prompt']==pack['expressions']['expressions'][k]['prompt'],key)
                check(manifest['expressions'][k]['sha256']==t['hash'],key)
            else:
                caption=read(root/'evidence'/pid/'appearance.json')['description']
                check(versions[0]['prompt']==pack['anchor']['neutral_prompt'].replace('{person}',caption),key)
            for i,v in enumerate(versions,1):
                draws+=1
                seed=v['seed']
                check(i==v['rev'] and hashes[v['src']]==v['sha256'],key)
                check(seed==versions[0 if i<=3 else 3]['seed'],key)
                if i>=4:check(seed!=versions[0]['seed'],key)
                d=root/'evidence'/pid/k/f'v{i}'
                m=read(d/'attempt.json')
                g=read(d/'generation.json')
                check(g['graph']['11']['inputs']['noise_seed']==m['seed']==seed,key)
                check(m['prompt']==v['prompt']==g['graph']['5']['inputs']['text'],key)
                check(m['output_sha256']==v['sha256'] and m['source_sha256']==batch['people'][pid],key)
                check(m['anchor_sha256']==(None if k=='neutral' else anchor['hash']),key)
                for part in ('generation','cutout'):
                    check(m[part+'_evidence_sha256']==digest(d/(part+'.json')),key)
                verdict=v['review'][-1]['verdict']
                check(verdict==('pass' if t['status']=='通过' and chosen==i else 'fail'),key)
            if t['status']=='未通过':
                unpassed.append(k)
                pick=read(root/'evidence'/pid/k/'selection.json')
                check(len(versions)==5 and pick['candidates']==[1,2,3,4,5] and pick['rev']==chosen and pick['sha256']==t['hash'],key)
                miss+=1
            else:
                check(t['status']=='通过' and len(versions)==chosen,key)
                success+=1
        check(unpassed==manifest.get('unpassed',[]),pid)
    log=[json.loads(x) for x in (root/'timings.jsonl').read_text('utf8').splitlines()]
    check(len(log)==len(perf['segments']),"steps")
    check(draws==perf['summary']['renders']==sum(r['stage']=='draw' and r['result']=='ok' for r in log),"renders")
    elapsed=(max(r['end'] for r in log)-min(r['start'] for r in log if r['stage']=='draw'))/1e9
    check(abs(elapsed-perf['summary']['elapsed'])<.001,"elapsed")
    print(f"OK: {len(hashes)} files, {len(result['cards'])} sheets, {draws} renders, {success} passed targets incl. anchors, {miss} marked, {len(log)} steps, {elapsed:.3f}s")
if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("folder",nargs="?",type=Path,default=Path(__file__).resolve().parents[1]/"test/handoff8")
    verify(ap.parse_args().folder.resolve())
