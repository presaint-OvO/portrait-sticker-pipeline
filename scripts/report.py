"""Timing report for the completed run. Keep elapsed time separate from accumulated worker time."""
from export import *
from statistics import median
from math import ceil
def fmt(x):
    return round(x,3)
def describe(x):
    if not x:return None
    return dict(n=len(x),avg=fmt(mean(x)),mid=fmt(median(x)),p90=fmt(sorted(x)[ceil(.9*len(x))-1]),total=fmt(sum(x)))
def secs(a,b):return (b-a)/1e9
def span(ls):return secs(min(r['start'] for r in ls),max(r['end'] for r in ls))
def phase(rev):
    return '首版' if rev==1 else '原 seed 返工' if rev<=3 else '新 seed 返工'
def output(name,columns,rows):
    with (DEST/(name+'.csv')).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f)
        w.writerow(columns)
        w.writerows(rows)
def report():
    cfg,jobs,votes,logs=get()
    gallery=read(DEST/'results.json')
    final=gallery['final']
    cards={c['pid']:c for c in gallery['cards']}
    first=min(group(logs,'draw'),key=lambda t:t['start'])
    end=max(logs,key=lambda t:t['end'])
    lf=RUN/'launch-ms.txt'
    launched=int(lf.read_text().splitlines()[0])*10**6 if lf.exists() else logs[0]['wall']
    ref=first['start']
    elapsed=secs(ref,end['end'])
    start=logs[0]['start']
    draw=group(logs,'draw')
    de=group(logs,'draw',False)
    da=group(logs,'draw',True)
    fde=group(logs,'draw',False,True)
    review=[r for r in logs if r['stage']=='review']
    picks=[r for r in logs if r['stage']=='pick']
    sheets=group(logs,'sheet')
    prep=group(logs,'prepare')
    if final:
        assert len(sheets)==len(prep)==len(cards) and len(fde)==len(cards)*15
        assert len(set(t['id'] for t in draw))==len(draw)
        assert len({t['thread'] for t in review+picks})<=OPTIONS.reviewers
    intervals=[]
    for r in logs:
        r['rel']=secs(ref,r['start'])
        r['wait']=max(0,secs(r['enqueued'],r['wall']))
        r['cool']=max(0,min(r['wait'],r['due']-r['enqueued']/1e9))
        r['queue']=max(0,r['wait']-r['cool'])
        r['text']=sum(t['ns'] for t in r['calls'] if t['mode']=='text')/1e9
        r['visual']=sum(t['ns'] for t in r['calls'] if t['mode']=='visual')/1e9
        r['gpu']=None
        if r['stage']=='draw' and r['result']=='ok':
            f=RUN/'items'/r['pid']/r['kind']/('v'+str(r['rev']))/'evidence'/r['kind']/'generation.json'
            events={k:v.get('timestamp') for k,v in read(f)['events']}
            if events.get('execution_success') and events.get('execution_start'):
                r['gpu']=(events['execution_success']-events['execution_start'])/1000
        if r['stage'] in ('review','pick'):intervals.extend([(r['start'],1),(r['end'],-1)])
    peak=active=0
    for _,delta in sorted(intervals):active+=delta;peak=max(peak,active)
    def elapsed_to(ls):
        return fmt(secs(ref,max(r['end'] for r in ls))) if ls else None
    def total(ls):return sum(t['seconds'] for t in ls)
    renders={r['id']:r.get('seed','') for r in draw}
    segments=[]
    details=[]
    for r in logs:
        stage=r['stage']; pid=r['pid']; k=r['kind']
        img=stage in ('draw','review','pick')
        caption=LABEL.get(k,'拼图')+(' V'+str(r['rev']) if img else '')
        name=cards[pid]['name']
        segments.append([r['thread'],fmt(r['rel']),fmt(r['seconds']),stage,caption,name,OUTCOME[r['result']],r['rev'],pid,k])
        details.append([name,cards[pid]['file'],LABEL.get(k,'拼图'),r['rev'] if img else '',STAGES[stage],OUTCOME[r['result']],
          phase(r['rev']) if stage in ('draw','review') else '',renders.get(r['id'],'') if stage in ('draw','review') else '',
          stamp(r['wall']),stamp(r['wall_end']),fmt(r['seconds']),fmt(r['rel']),fmt(r['queue']),fmt(r['cool']),
          r['gpu'],fmt(r['visual']) if r['calls'] else '',fmt(r['text']) if r['calls'] else '',r['thread'],r.get('error','')])
    output('timing',['角色','输入文件','目标','版本','阶段','结果','种子策略','seed','开始（北京时间）','结束（北京时间）','执行秒','相对首次生成开始秒','排队秒','退避秒','ComfyUI 执行秒（已含）','看图调用秒（已含）','纯文本调用秒（已含）','线程','异常'],details)
    def sec(ls):return [t['seconds'] for t in ls]
    def q(ls):return [t['queue'] for t in ls]
    stageset=[
        ('外观描述（含首张加载）',sec(prep)),('中性锚点生成',sec(da)),('中性锚点评审',sec(group(logs,'review',True))),
        ('单张表情生成',sec(de)),('单张表情评审',sec(group(logs,'review',False))),('五版择优',sec(group(logs,'pick'))),('4×4 拼图',sec(sheets)),
        ('技术异常调用',sec([r for r in logs if r['result']=='error'])),
        ('其中 · ComfyUI 执行',[r['gpu'] for r in draw if r['gpu'] is not None]),
        ('其中 · 看图评审调用',[c['ns']/1e9 for r in review for c in r['calls'] if c['mode']=='visual']),
        ('其中 · 纯文本纠错调用',[c['ns']/1e9 for r in review for c in r['calls'] if c['mode']=='text']),
        ('生成前排队',q(draw)),('评审前排队',q(review)),('择优前排队',q(picks)),
        ('返工前退避',[r['cool'] for r in draw if r['rev']>1])]
    stats=[dict(label=k,**describe(x)) for k,x in stageset if x]
    output('stages',['计时项','次数','均值秒','中位数秒','P90 秒','累计秒'],[list(s.values()) for s in stats])
    revision=[]
    for rev in range(1,6):
        rs=[r for r in de if r['rev']==rev]
        vs=[r for r in review if r['kind']!='neutral' and r['rev']==rev]
        passed=sum(r['result']=='pass' for r in vs)
        failed=sum(r['result']=='fail' for r in vs)
        if final:assert passed+failed==len(rs)
        revision.append(dict(v=rev,group=phase(rev),n=len(rs),passed=passed,failed=failed,draw=fmt(total(rs)),review=fmt(total(vs)),wait=fmt(sum(q(rs+vs)))))
    targets=[]
    for pid,c in cards.items():
        for k,t in c['tiles'].items():
            if not t['selected']:continue
            rs=[r for r in logs if r['pid']==pid and r['kind']==k and r['stage'] not in ('prepare','sheet')]
            d=[r for r in rs if r['stage']=='draw' and r['result']=='ok']
            firstdraw=d[0]
            last=max(r['end'] for r in rs)
            gen=sum(r['seconds'] for r in rs if r['stage']=='draw')
            rv=sum(r['seconds'] for r in rs if r['stage']=='review')
            pick=sum(r['seconds'] for r in rs if r['stage']=='pick')
            wait=sum(q(rs))
            backoff=sum(r['cool'] for r in rs)
            v=t['selected']
            assert len(d)<=5 and all(r['seed']==d[0]['seed'] for r in d[:3])
            if len(d)>=4:assert d[3]['seed']!=d[0]['seed'] and all(r['seed']==d[3]['seed'] for r in d[3:])
            if t['status']=='未通过':assert len(d)==5 and pick>0
            # Elapsed after the first draw excludes only the initial wait.
            latency=secs(firstdraw['start'],last)
            full=latency+firstdraw['wait']
            targets.append(dict(pid=pid,name=c['name'],kind=k,label=t['label'],status=t['status'],selected=v,n=len(d),
                 initial=d[0]['seed'],other=d[3]['seed'] if len(d)>=4 else '',chosen=d[v-1]['seed'],
                 gen=fmt(gen),review=fmt(rv),pick=fmt(pick),queue=fmt(wait),cool=fmt(backoff),
                 released=fmt(full),latency=fmt(latency),active=fmt(gen+rv+pick),start=fmt(firstdraw['rel']),end=fmt(secs(ref,last)),reason=t.get('reason','')))
    output('targets',['编号','角色','目标代码','目标','结果','选用版','总版数','初始seed','新seed','选用seed','生成秒','评审秒','择优秒','排队秒','退避秒','发布任务至结论秒','首版生成开始至结论秒','实际执行累计秒','相对首次生成起点秒','相对首次生成终点秒','择优理由'],[list(t.values()) for t in targets])
    expr=[t for t in targets if t['kind']!='neutral']
    anchor=[t for t in targets if t['kind']=='neutral']
    per=[]
    for pid,c in cards.items():
        a=next((t for t in anchor if t['pid']==pid),None)
        ts=[t for t in expr if t['pid']==pid]
        ls=[t for t in logs if t['pid']==pid]
        f=[r for r in fde if r['pid']==pid]
        sh=[r for r in sheets if r['pid']==pid]
        if not a or not f:continue
        ownstart=min(r['start'] for r in ls if r['stage']=='draw')
        ownend=max(r['end'] for r in ls)
        aend=max(r['end'] for r in ls if r['kind']=='neutral')
        prepsec=total([r for r in prep if r['pid']==pid])
        lastdraw=max(r['end'] for r in ls if r['stage']=='draw')
        per.append(dict(pid=pid,name=c['name'],caption=fmt(prepsec),anchor=a['n'],anchorStatus=a['status'],anchorSec=a['latency'],firstActive=fmt(total(f)),firstSpan=fmt(secs(aend,max(r['end'] for r in f))),
             total=sum(t['n'] for t in ts),once=c['first'],switched=sum(t['n']>=4 for t in ts),passed=c['passed'],unpassed=sum(t['status']=='未通过' for t in ts),
             lastDraw=fmt(secs(aend,lastdraw)),post=fmt(secs(aend,ownend)),duration=fmt(secs(ownstart,ownend)),fromPrep=fmt(span(ls)),finish=fmt(secs(ref,ownend)),sheet=c['sheet']))
    output('people',['编号','角色','外观描述秒','锚点版数','锚点结论','锚点首版至结论秒','15张首版生图累计秒','锚点确定至首版出齐秒','表情总版数','表情首版通过','换种子目标数','表情通过','表情未通过','锚点确定至最后表情出图秒','锚点确定至拼图秒','本角色首次锚点生成至拼图秒','外观描述启动至拼图秒','距全批首次生成完成时刻秒','拼图文件'],[list(a.values()) for a in per])
    if final:assert len(targets)==len(cards)*16 and len(per)==len(cards)
    summary=dict(configured=OPTIONS.reviewers,hasLaunch=lf.exists(),start=stamp(first['wall']),end=stamp(end['wall_end']),launch=stamp(launched),launchSpan=fmt(secs(launched,end['wall_end'])),
        setup=fmt(secs(launched,first['wall'])),elapsed=fmt(elapsed),lastDraw=elapsed_to(draw),firstPass=elapsed_to(fde),firstDraws=fmt(total(fde)),
        firstComplete=fmt(secs(ref,min(r['end'] for r in sheets))) if sheets else None,
        renders=len(draw),expressions=len(de),anchors=len(da),peak=peak,reviewCalls=len(review),
        reviewErrors=sum(r['result']=='error' for r in review),unsure=sum(r['result']=='unsure' for r in review),
        lane=fmt(total(draw)/elapsed),rvConcurrency=fmt(total(review+picks)/elapsed),attempt=describe(sec(draw)),captions=fmt(total(prep)),
        anchorLatency=describe([t['latency'] for t in anchor]),exprLatency=describe([t['latency'] for t in expr]),
        exprService=describe([t['active'] for t in expr]),exprFull=describe([t['released'] for t in expr]),personLatency=describe([t['duration'] for t in per]),
        firstLatency=describe([t['latency'] for t in expr if t['n']==1]),prepStart=fmt(logs[0]['rel']),
        exprCount=len(expr),passed=sum(t['status']=='通过' for t in expr),fixed=sum(t['status']=='通过' and 2<=t['n']<=3 for t in expr),
        newpass=sum(t['status']=='通过' and t['n']>=4 for t in expr),changed=sum(t['n']>=4 for t in expr),
        anchorMiss=sum(t['status']=='未通过' for t in anchor),firstPrompt=describe(sec(fde)),final=final)
    d=dict(summary=summary,steps=stats,revision=revision,people=per,targets=targets,segments=segments)
    (DEST/'performance.json').write_text(json.dumps(d,indent=1,ensure_ascii=False),'utf8')
    tpl=(HOME/'report.html').read_text('utf8')
    if not OPTIONS.overview:tpl=tpl.replace('<a href="overview.png">拼图总览</a>','')
    tpl=tpl.replace('8 路并行评审',str(OPTIONS.reviewers)+' 路并行评审')
    (DEST/'report.html').write_text(tpl.replace('/*DATA*/',json.dumps(d,ensure_ascii=False).replace('</','<\\/')),'utf8')
    print(json.dumps(summary,ensure_ascii=False))
if __name__=='__main__':report()
