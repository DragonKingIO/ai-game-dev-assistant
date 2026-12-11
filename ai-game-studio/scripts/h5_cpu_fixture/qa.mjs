import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {copyFile,mkdir,readFile,writeFile} from 'node:fs/promises';
import {createServer} from 'node:http';
import {performance} from 'node:perf_hooks';
import {chromium} from 'playwright-core';

function mark(engine,step){console.log('H5_STEP '+engine+' '+step);}

const engines=['three','babylon','phaser'];
const files={
  'three.module.js':'three/build/three.module.js', 'three.core.js':'three/build/three.core.js',
  'babylon.js':'babylonjs/babylon.js', 'phaser.js':'phaser/dist/phaser.min.js'
};
if (process.argv[2]==='build') {
  await mkdir('dist');
  for(const [name,src] of Object.entries(files)) await copyFile('node_modules/'+src,'dist/'+name);
  await copyFile('scene.js','dist/scene.js');
  await writeFile('dist/index.html','<!doctype html><meta charset=utf-8><style>*{margin:0}canvas{display:block}</style><body>');
} else if(process.argv[2]==='test') {
  const server=createServer(async(req,res)=>{
    try {
      const name=req.url.slice(1);
      if(engines.includes(name)){
        const lib=name==='three'?'':`<script src="/${name}.js"></script>`;
        res.setHeader('Content-Type','text/html');
        res.end(await readFile('dist/index.html','utf8')+lib+'<script src="/scene.js"></script>');
      } else if(Object.hasOwn(files,name)||name==='scene.js'){
        res.setHeader('Content-Type','application/javascript');
        res.end(await readFile('dist/'+name));
      } else {res.writeHead(404);res.end();}
    } catch {res.writeHead(500);res.end();}
  });
  await new Promise((resolve,reject)=>server.once('error',reject).listen(0,'127.0.0.1',resolve));
  const origin='http://127.0.0.1:'+server.address().port;
  let browser;
  try {
    mark('browser','launch');
    const gpu = process.env.STUDIO_H5_NVIDIA === 'T4';
    const args = gpu
      ? ['--use-angle=vulkan','--enable-features=Vulkan','--disable-vulkan-surface','--disable-software-rasterizer','--disable-dev-shm-usage']
      : ['--use-gl=angle','--use-angle=swiftshader','--enable-unsafe-swiftshader','--disable-dev-shm-usage'];
    browser=await chromium.launch({executablePath:process.env.H5_CHROME,headless:true,
      args, timeout:25000});
    const result={browser:browser.version(),node:process.version,backend:gpu?'nvidia-vulkan':'cpu-swiftshader',engines:{},artifacts:{}};
    await mkdir('results');
    for(const name of engines){
      mark(name,'load');
      const start=performance.now();
      const page=await browser.newPage({viewport:{width:480,height:320},deviceScaleFactor:1});
      const errors=[];
      page.on('pageerror',err=>errors.push(err.message));
      await page.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
      await page.goto(origin+'/'+name);
      mark(name,'geometry');
      await page.waitForFunction(()=>window.probe||window.fixtureError);
      const error=await page.evaluate(()=>window.fixtureError);
      assert.ok(!error,error);
      const settle=()=>page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
      const snap=()=>page.locator('canvas').screenshot();
      const hash=b=>createHash('sha256').update(b).digest('hex');
      await settle();
      mark(name,'renderer');
      const initial=await page.evaluate(()=>window.probe());
      if (gpu) {
        assert.match(initial.renderer,/Vulkan.*NVIDIA.*\bT4\b/i);
        assert.doesNotMatch(initial.renderer,/SwiftShader|llvmpipe|lavapipe|software/i);
      } else {
        assert.match(initial.renderer,/SwiftShader/i);
      }
      assert.ok(initial.geometry>0 && initial.clicks===0);
      mark(name,'idle-frame');
      const before=hash(await snap());
      assert.equal(hash(await snap()),before,'idle frame must be stable');
      const [x,y]=await page.evaluate(()=>window.hitPoint||[240,160]);
      mark(name,'click');
      await page.mouse.click(x,y);
      await page.waitForFunction(()=>window.probe().clicks===1);
      await settle();
      mark(name,'changed-frame');
      const after=await snap();
      assert.notEqual(hash(after),before,'click must change the rendered frame');
      mark(name,'page-errors');
      assert.deepEqual(errors,[]);
      const filename=name+'.png';
      await writeFile('results/'+filename,after);
      result.artifacts[filename]={sha256:hash(after),bytes:after.length};
      const final = await page.evaluate(()=>window.probe());
      assert.equal(final.renderer,initial.renderer);
      result.engines[name]={...final,before_sha256:before,seconds:(performance.now()-start)/1000};
      await page.close();
    }
    await writeFile('results/report.json',JSON.stringify(result));
  } finally {try {await browser?.close();} finally {server.close();}}
} else throw Error('Unknown QA stage');
