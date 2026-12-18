const fs=require("node:fs"), path=require("node:path"), {pathToFileURL}=require("node:url")
const {chromium}=require('playwright')
const base=path.resolve(process.argv[2])
const data=JSON.parse(fs.readFileSync(path.join(base,"results.json"),"utf8"))
function section(p){
 const tiles=Object.values(p.tiles).map(t=>'<figure><img src="'+(t.src||t.versions.at(-1).src)+'"><figcaption class="'+(t.status==='未通过'?'no':'')+'">'+(t.label==='中性锚点'?'中性锚点':t.label)+(t.status==='未通过'?' · 未通过':'')+'</figcaption></figure>').join('')
 return '<section><div class="source"><b>'+p.id.slice(1)+'</b><img src="'+p.original+'"><strong>'+p.name.replaceAll('&','&amp;').replaceAll('<','&lt;')+'</strong><span>'+p.passed+' / 15 通过</span></div><div class="grid">'+tiles+'</div></section>'
}
const html='<!doctype html><html lang="zh-Hans"><meta charset="utf-8"><base href="'+pathToFileURL(base+'/').href+'"><style>*{box-sizing:border-box}body{background:#ecf1f4;color:#26394b;padding:18px;margin:0;font:16px/1.4 "Microsoft YaHei",sans-serif}header{display:flex;justify-content:space-between;align-items:center;padding:0 6px 12px}h1{font-size:27px;letter-spacing:1px;margin:0}small,span{color:#546d77}section{display:grid;grid-template-columns:145px 1fr;gap:4px;border-radius:12px;background:white;padding:6px 8px;margin-bottom:10px}.source{display:flex;gap:6px;flex-direction:column;align-items:center;justify-content:center;overflow:hidden;background:#eef5f4;border-radius:8px;font-size:16px}.source b{color:#077862;font:600 18px/1.2 Segoe UI}.source img{width:129px;max-height:181px;object-fit:contain;border-radius:5px}.source span{font-size:14px}.grid{display:grid;grid-template-columns:repeat(8,1fr);gap:4px}figure{margin:0;text-align:center;position:relative}figure img{width:100%;aspect-ratio:1;object-fit:contain;display:block}figcaption{font-size:14px;font-weight:600}.no{background:#fff0eb;color:#972d16;border-radius:5px}.grid figure:first-child{color:#067461}section:last-child{margin-bottom:0}</style><header><h1>两阶段返工 · 生成结果</h1><small>V1–3 原 seed　·　V4–5 新 seed　·　橙色为择优未通过　 /　 FLUX.2 Klein 9B　 /　 Gated '+data.commit.slice(0,7)+'</small></header>'+data.cards.map(section).join('')+'</html>'
;(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME_BIN || 'C:/Program Files/Google/Chrome/Application/chrome.exe',headless:true})
 try{
 const page=await browser.newPage({viewport:{width:1250,height:820}})
 fs.writeFileSync('contact.html',html)
 await page.goto(pathToFileURL(path.resolve('contact.html')).toString())
 await page.evaluate(()=>Promise.all([...document.images].map(i=>i.decode())))
 const file=data.final?path.join(base,'overview.png'):'draft.png'
 await page.screenshot({path:file,fullPage:true})
 console.log('Image count',await page.locator('img').count(),file)
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
