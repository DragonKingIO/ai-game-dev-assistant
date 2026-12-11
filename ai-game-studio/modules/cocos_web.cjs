const fs = require('node:fs');
const path = require('node:path');
const [engine, out] = process.argv.slice(2);
async function build() {
    const manifest = require(path.join(engine, 'package.json'));
    if (manifest.name !== 'cocos-creator' || manifest.version !== '3.8.8') {
        throw new Error('Expected the Cocos Creator 3.8.8 engine directory');
    }
    const {buildEngine} = require(path.join(engine, 'node_modules/@cocos/ccbuild'));
    const result = await buildEngine({
        engine, out, mode: 'BUILD', platform: 'HTML5', moduleFormat: 'esm',
        features: ['base', 'gfx-webgl'], compress: false
    });
    if (result.hasCriticalWarns) throw new Error('Critical Cocos compiler warnings');
    if (!fs.statSync(path.join(out, 'cc.js')).size) throw new Error('Empty runtime');
    console.log(JSON.stringify(result));
}
build().catch(error => { console.error(error); process.exitCode = 1; });
