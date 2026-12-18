const {chromium}=require('playwright')
const {pathToFileURL}=require('node:url')
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
(async()=>{
  const base=path.resolve(process.argv[2])
  const data=JSON.parse(fs.readFileSync(path.join(base,'results.json'),'utf8'))
  const browser=await chromium.launch({executablePath:process.env.CHROME_BIN || 'C:/Program Files/Google/Chrome/Application/chrome.exe',headless:true})
  try{
    const page=await browser.newPage({viewport:{width:1200,height:1070}})
    let errors=[];page.on('pageerror',e=>errors.push(e.message));page.on('requestfailed',r=>{if(!(r.failure()?.errorText||'').includes('ABORTED'))errors.push(r.url())})
    await page.goto(pathToFileURL(path.join(base,'index.html')).toString())
    await page.screenshot({path:'desktop.png',fullPage:true})
    let count=0
    for(let i=0;i<data.cards.length;i++){
      await page.locator('[data-i="'+i+'"]').click()
      let c=data.cards[i]
      assert.equal(await page.locator('#grid button').count(),Object.keys(c.tiles).length)
      if(c.sheet)assert.equal(await page.locator('#download a[download]').getAttribute('href'),c.sheet)
      for(let [k,t] of Object.entries(c.tiles)){
        await page.locator('[data-k="'+k+'"]').evaluate(b=>b.click())
        if(t.selected)assert.equal(await page.locator('aside img').getAttribute('src'),t.src)
        for(let v of t.versions){
          await page.locator('[data-v="'+v.rev+'"]').evaluate(b=>b.click())
          const url=await page.locator('aside img').getAttribute('src')
          assert.ok(fs.existsSync(path.join(base,url)))
          assert.equal(url,t.selected===v.rev?t.src:v.src)
          assert.equal(await page.locator('aside img').evaluate(async img=>{await img.decode(); return img.naturalWidth}),768)
          count++
        }
      }
    }
    await page.setViewportSize({width:390,height:844})
    await page.locator('[data-i="0"]').click()
    await page.screenshot({path:'mobile.png',fullPage:true})
    assert.equal(await page.evaluate(()=>document.body.scrollWidth<=window.innerWidth),true)
    assert.deepEqual(errors,[])
    console.log(count,'versions validated','final',data.final)
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
