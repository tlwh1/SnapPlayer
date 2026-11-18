const { chromium } = require('playwright');
const fs = require('node:fs/promises');
const path = require('node:path');
const assert = require('node:assert/strict');
(async()=>{
 const root=__dirname, browser=await chromium.launch({channel:'chrome',headless:true});
 try{
  const context=await browser.newContext({viewport:{width:1440,height:1000},reducedMotion:'reduce'});
  const page=await context.newPage();const pageErrors=[],blocked=[];
  page.on('pageerror',e=>pageErrors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('substream.playerSettings.v1',JSON.stringify({localLlmModel:'mradermacher/translategemma-4b-it-GGUF',translatorBackend:'llm_local'})));
  await page.route('**/api/**',async route=>{const req=route.request();if(req.method()!=='GET'){blocked.push({method:req.method(),url:req.url()});return route.fulfill({status:200,contentType:'application/json',body:'{}'});}return route.continue();});
  await page.goto('http://127.0.0.1:4900/',{waitUntil:'networkidle'});
  await page.waitForFunction(()=>document.querySelector('#playerLocalLlmModel').value==='unsloth/gemma-3-12b-it-GGUF');
  const selector=await page.locator('#playerLocalLlmModel option').evaluateAll(opts=>opts.map(o=>({id:o.value,text:o.textContent})));
  assert.ok(!selector.some(o=>o.id.includes('translategemma-4b')));
  const saved=await page.evaluate(()=>JSON.parse(localStorage.getItem('substream.playerSettings.v1')||'{}').localLlmModel);
  assert.equal(saved,'unsloth/gemma-3-12b-it-GGUF');
  await page.locator('#tabSettingsBtn').click();
  await page.screenshot({path:path.join(root,'assets/studio-retired-model-settings.jpg'),type:'jpeg',quality:85});
  await page.locator('#modelManagerBtn').click();
  await page.locator('#modelManagerModal:not(.hidden)').waitFor();
  await page.waitForFunction(()=>document.querySelector('#modelManagerList').children.length>0);
  const managerText=await page.locator('#modelManagerList').innerText();
  assert.ok(!managerText.includes('mradermacher/translategemma-4b-it-GGUF'));
  assert.ok(!managerText.includes('TranslateGemma 4B'));
  await page.screenshot({path:path.join(root,'assets/studio-retired-model-manager.jpg'),type:'jpeg',quality:85});
  await page.keyboard.press('Escape');
  await page.setViewportSize({width:390,height:844});
  const mobile=await page.evaluate(()=>({viewport:innerWidth,documentWidth:document.documentElement.scrollWidth}));
  assert.equal(mobile.documentWidth,mobile.viewport);
  await page.screenshot({path:path.join(root,'assets/studio-retired-model-mobile.jpg'),type:'jpeg',quality:80,fullPage:true});
  assert.deepEqual(blocked,[]);assert.deepEqual(pageErrors,[]);
  const result={title:await page.title(),retiredChoiceInSelector:false,retiredChoiceInModelManager:false,formerStoredChoiceResetsTo:saved,remainingModels:selector.map(x=>x.text),mobile,pageErrors,interceptedWrites:blocked};
  await fs.writeFile(path.join(root,'retirement-browser-evidence.json'),JSON.stringify(result,null,2));
  console.log(JSON.stringify(result,null,2));
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
