const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

async function compile(sdk, source) {
    const manifest = JSON.parse(fs.readFileSync(path.join(sdk, 'package.json'), 'utf8'));
    if (manifest.name !== 'miniprogram-ci' || manifest.version !== '2.1.31') {
        throw new Error('Expected a trusted miniprogram-ci 2.1.31 installation');
    }
    const ci = require(path.join(sdk, 'dist/index.js'));
    const project = new ci.WebProject({projectPath: source});
    const config = project.getProjectConfig();
    if (config.compileType !== 'game') throw new Error('Expected a miniGame project');
    project.type = 'miniGame';
    const graph = await ci.analyseCode(project);
    const compiled = await ci.getCompiledResult(
        {project, setting: {minify: true}, threads: 1}, 'compiled.zip'
    );
    if (!compiled['game.js'] || !compiled['game.json']) throw new Error('Incomplete game output');
    const files = Object.entries(compiled).map(([name, bytes]) => ({
        name, bytes: Buffer.byteLength(bytes),
        sha256: crypto.createHash('sha256').update(bytes).digest('hex')
    }));
    fs.writeFileSync('receipt.json', JSON.stringify({
        sdk: manifest.name, version: manifest.version, api: 'getCompiledResult',
        target: 'mini-weixin', projectType: project.type, analysisFiles: graph.files.length,
        analysisModules: graph.modules.length, files
    }));
}
compile(...process.argv.slice(2)).then(() => process.exit(0)).catch(error => {
    console.error(error);
    process.exit(1);
});
