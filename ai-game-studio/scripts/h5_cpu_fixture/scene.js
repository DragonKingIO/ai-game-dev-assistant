// Static geometry deliberately changes only after a hit on the rendered object.
(async () => {
  const name = location.pathname.slice(1);
  let clicks = 0;
  let stats;
  if (name === 'three') {
    const T = await import('/three.module.js');
    const renderer = new T.WebGLRenderer({antialias:true});
    renderer.setSize(480, 320);
    document.body.append(renderer.domElement);
    renderer.setClearColor(0x173239);
    const scene = new T.Scene();
    const camera = new T.PerspectiveCamera(40, 1.5, 0.1, 50);
    camera.position.z = 5;
    const mesh = new T.Mesh(new T.BoxGeometry(1.6,1.4,1.1), new T.MeshNormalMaterial());
    mesh.rotation.set(.3,.5,0);
    scene.add(mesh);
    const draw = () => renderer.render(scene,camera);
    draw();
    renderer.domElement.onclick = event => {
      const ray = new T.Raycaster();
      ray.setFromCamera(new T.Vector2(event.offsetX / 240 - 1, 1 - event.offsetY / 160), camera);
      if (!ray.intersectObject(mesh).length) return;
      clicks++;
      mesh.position.x = .9;
      draw();
    };
    stats = () => ({version:T.REVISION, geometry:renderer.info.render.triangles});
  } else if (name === 'babylon') {
    const B = window.BABYLON;
    const canvas = document.createElement('canvas');
    canvas.width=480; canvas.height=320;
    document.body.append(canvas);
    const engine = new B.Engine(canvas,true);
    const scene = new B.Scene(engine);
    scene.clearColor = new B.Color4(.09,.18,.21,1);
    new B.ArcRotateCamera('camera',.8,1,5,B.Vector3.Zero(),scene);
    new B.HemisphericLight('sun',new B.Vector3(1,1,0),scene);
    const mesh = B.MeshBuilder.CreateTorusKnot('beacon',{radius:.78,tube:.25},scene);
    const mat = new B.StandardMaterial('brass',scene);
    mat.diffuseColor = new B.Color3(1,.67,.24);
    mesh.material = mat;
    await scene.whenReadyAsync();
    engine.runRenderLoop(() => scene.render());
    // Select a projected point on the knot, avoiding its central hole.
    scene.render();
    let target;
    for (let x=240; x<360 && !target; x+=2) {
      if (scene.pick(x,160,m=>m===mesh).hit) target=[x,160];
    }
    if (!target) throw Error('No pickable knot');
    window.hitPoint=target;
    canvas.onclick = event => {
      if (!scene.pick(event.offsetX,event.offsetY,m=>m===mesh).hit) return;
      clicks++;
      mat.diffuseColor=new B.Color3(.1,.8,.7);
      mesh.scaling.setAll(.70);
    };
    stats = () => ({version:B.Engine.Version, geometry:mesh.getTotalVertices()});
  } else if (name === 'phaser') {
    let ready;
    const created = new Promise(resolve=>{ready=resolve;});
    const game = new Phaser.Game({type:Phaser.WEBGL,width:480,height:320,audio:{noAudio:true},
      backgroundColor:'#173239',banner:false,scene:{create(){
        const star = this.add.star(240,160,5,26,70,0xffbd62);
        this.add.circle(240,160,11,0x73b8aa);
        star.setInteractive(new Phaser.Geom.Circle(70,70,65),Phaser.Geom.Circle.Contains);
        star.on('pointerdown',()=>{clicks++;star.setPosition(320,160);star.setFillStyle(0x32c7a4);});
        ready();
      }}});
    await created;
    if (game.renderer.type !== Phaser.WEBGL) throw Error('Expected Phaser WebGL');
    stats = () => ({version:Phaser.VERSION, geometry:game.scene.scenes[0].children.length});
  } else throw Error('Unknown fixture');
  const canvas = document.querySelector('canvas');
  const gl = canvas.getContext('webgl2') || canvas.getContext('webgl');
  const info = gl.getExtension('WEBGL_debug_renderer_info');
  window.probe = () => ({...stats(), clicks, renderer:gl.getParameter(info.UNMASKED_RENDERER_WEBGL)});
})().catch(error=>{window.fixtureError=String(error);});
