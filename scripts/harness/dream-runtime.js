// dream-runtime.js: scene side of the dream-loop harness contract (three.js).
// Copy this file next to the scene and call installDream() once the renderer exists.
//
//   import { installDream } from './dream-runtime.js';
//   const dream = installDream({
//     THREE, renderer, scene, camera,
//     render: () => composer.render(),          // the normal beauty render (post-processing included)
//     params: {                                 // every number the optimizer may tune: value, min, max
//       'camera.fov':   { value: 59, min: 40, max: 75 },
//       'sun.elev':     { value: 4,  min: -2, max: 15 },
//     },
//     apply: (p) => { camera.fov = p['camera.fov']; camera.updateProjectionMatrix(); ... },
//     hud: document.getElementById('ui'),      // optional DOM overlay, hidden for ID passes
//   });
//   dream.element('<element-id>', group);     // tag every object with the target element id it renders
//   ...load assets...
//   dream.markReady();
//
// In capture mode (?capture=1) use dream.time() as your clock: it is frozen, so frames are deterministic.
// Params load from ./params.json and ./params/<element>.json (written by tune.mjs) and override the defaults above.

export function installDream({ THREE, renderer, scene, camera, render, params = {}, apply = () => {}, hud = null, paramFiles = null }) {
  const url = new URL(location.href);
  const capture = url.searchParams.has('capture');
  let frozenT = parseFloat(url.searchParams.get('t') || '0');
  const t0 = performance.now();
  const values = Object.fromEntries(Object.entries(params).map(([k, v]) => [k, v.value]));
  const elements = new Map(); // id -> Set<Object3D>
  let readyResolve;
  const ready = new Promise((r) => (readyResolve = r));
  // Saved params: params.json (global) then params/<element>.json (one file per element, so parallel workers
  // tuning different elements never overwrite each other). Later files win.
  const files = paramFiles || ['params.json', ...new Set(Object.keys(params).filter((k) => k.includes('.')).map((k) => `params/${k.split('.')[0]}.json`))];
  const paramsLoaded = Promise.all(files.map((f) => fetch(f, { cache: 'no-store' }).then((r) => (r.ok ? r.json() : {})).catch(() => ({}))))
    .then((all) => { for (const saved of all) for (const [k, v] of Object.entries(saved || {})) if (k in values && typeof v === 'number') values[k] = v; })
    .then(() => apply({ ...values }));

  const idShader = (THREE, depthMode = false) => new THREE.ShaderMaterial({
    defines: depthMode === 'facing' ? { FACING_MODE: 1 } : depthMode ? { DEPTH_MODE: 1 } : {},
    uniforms: { idColor: { value: new THREE.Vector3() }, map: { value: null }, useMap: { value: 0 }, cutoff: { value: 0.5 } },
    vertexShader: `
      #include <common>
      #include <skinning_pars_vertex>
      #include <morphtarget_pars_vertex>
      #include <logdepthbuf_pars_vertex>
      varying vec2 vUv;
      varying float vViewZ;
      void main() {
        vUv = uv;
        #include <skinbase_vertex>
        #include <begin_vertex>
        #include <morphtarget_vertex>
        #include <skinning_vertex>
        #include <project_vertex>
        vViewZ = -mvPosition.z;
        #include <logdepthbuf_vertex>
      }`,
    fragmentShader: `
      #include <logdepthbuf_pars_fragment>
      uniform vec3 idColor; uniform sampler2D map; uniform float useMap; uniform float cutoff;
      varying vec2 vUv;
      varying float vViewZ;
      void main() {
        #include <logdepthbuf_fragment>
        if (useMap > 0.5 && texture2D(map, vUv).a < cutoff) discard;
        #ifdef DEPTH_MODE
          gl_FragColor = vec4(vViewZ, 0.0, 0.0, 1.0);
        #elif defined(FACING_MODE)
          gl_FragColor = vec4(gl_FrontFacing ? 1.0 : 0.0, gl_FrontFacing ? 0.0 : 1.0, 0.0, 1.0);
        #else
          gl_FragColor = vec4(idColor, 1.0);
        #endif
      }`,
  });

  function ownerOf(obj) {
    for (let o = obj; o; o = o.parent) for (const [id, set] of elements) if (set.has(o)) return id;
    return null;
  }

  // Render each tagged element as a flat code color: R = index, G = index ^ 0x5A, B = 255. Untagged = black.
  // View offset (novel-view checks): applied around every harness render, camera-local metres + degrees.
  let viewOffset = null, applying = false;
  function withView(fn) {
    if (!viewOffset || applying) return fn();
    applying = true;
    const p = camera.position.clone(), q = camera.quaternion.clone();
    camera.translateX(viewOffset.dx || 0); camera.translateY(viewOffset.dy || 0); camera.translateZ(viewOffset.dz || 0);
    camera.rotateY(((viewOffset.yaw || 0) * Math.PI) / 180); camera.rotateX(((viewOffset.pitch || 0) * Math.PI) / 180);
    if (viewOffset.turn || viewOffset.look) {
      // look-around views: level the camera, turn about world up, then look up/down (degrees)
      const fwd = new THREE.Vector3(0, 0, -1).applyQuaternion(camera.quaternion);
      const heading = Math.atan2(-fwd.x, -fwd.z) + ((viewOffset.turn || 0) * Math.PI) / 180;
      camera.quaternion.setFromEuler(new THREE.Euler(((viewOffset.look || 0) * Math.PI) / 180, heading, 0, 'YXZ'));
    }
    camera.updateMatrixWorld(true);
    try { return fn(); } finally { camera.position.copy(p); camera.quaternion.copy(q); camera.updateMatrixWorld(true); applying = false; }
  }
  // While a harness view is set, every render of this camera uses it, including the scene's own animation loop:
  // otherwise a loop frame drawn between the harness render and its screenshot shows the unmoved view.
  const origRender = renderer.render.bind(renderer);
  renderer.render = (s, c) => (viewOffset && c === camera && !applying ? withView(() => origRender(s, c)) : origRender(s, c));
  const renderView = () => withView(render);

  let idTarget = null, depthTarget = null;
  function drawIds(indexMap, toTarget = false, depthMode = false) {
    const saved = [];
    const prev = { bg: scene.background, fog: scene.fog, tm: renderer.toneMapping, clear: renderer.getClearColor(new THREE.Color()), alpha: renderer.getClearAlpha() };
    const cache = new Map();
    scene.traverse((o) => {
      if (!(o.isMesh || o.isPoints || o.isLine || o.isSprite)) return;
      const id = ownerOf(o);
      const idx = id != null ? indexMap[id] || 0 : 0;
      if (o.isSprite || o.isLine || o.isPoints) { saved.push([o, o.material, o.visible]); o.visible = false; return; }
      const srcMat = Array.isArray(o.material) ? o.material[0] : o.material;
      const key = `${depthMode}|${idx}|${srcMat && srcMat.map ? srcMat.map.uuid : ''}|${srcMat ? srcMat.side : 0}`;
      let m = cache.get(key);
      if (!m) {
        m = idShader(THREE, depthMode);
        m.uniforms.idColor.value.set(idx / 255, (idx ^ 0x5a) / 255, idx ? 1 : 0);
        if (srcMat && srcMat.map && (srcMat.alphaTest > 0 || srcMat.transparent)) {
          m.uniforms.map.value = srcMat.map; m.uniforms.useMap.value = 1; m.uniforms.cutoff.value = Math.max(0.3, srcMat.alphaTest || 0.5);
        }
        m.side = srcMat ? srcMat.side : THREE.FrontSide;
        cache.set(key, m);
      }
      saved.push([o, o.material, o.visible]);
      o.material = m;
      if (srcMat && srcMat.transparent && !(srcMat.map) && (depthMode ? id == null : idx === 0)) o.visible = false; // untagged glows/haze: skip
    });
    scene.background = null; scene.fog = null; renderer.toneMapping = THREE.NoToneMapping;
    renderer.setClearColor(0x000000, 1);
    if (toTarget) {
      const size = renderer.getDrawingBufferSize(new THREE.Vector2());
      const isDepth = depthMode === true;
      const cur = isDepth ? depthTarget : idTarget;
      let rt = cur;
      if (!rt || rt.width !== size.x || rt.height !== size.y) {
        rt && rt.dispose();
        rt = new THREE.WebGLRenderTarget(size.x, size.y, { samples: 0, depthBuffer: true,
          type: isDepth ? THREE.FloatType : THREE.UnsignedByteType, minFilter: THREE.NearestFilter, magFilter: THREE.NearestFilter });
        if (isDepth) depthTarget = rt; else idTarget = rt;
      }
      renderer.setRenderTarget(rt);
    } else renderer.setRenderTarget(null);
    renderer.clear();
    withView(() => renderer.render(scene, camera));
    renderer.setRenderTarget(null);
    for (const [o, mat, vis] of saved) { o.material = mat; o.visible = vis; }
    scene.background = prev.bg; scene.fog = prev.fog; renderer.toneMapping = prev.tm; renderer.setClearColor(prev.clear, prev.alpha);
    for (const m of cache.values()) m.dispose();
  }

  const api = {
    capture,
    ready,
    time: () => (capture ? frozenT : (performance.now() - t0) / 1000),
    element(id, obj) {
      if (!elements.has(id)) elements.set(id, new Set());
      elements.get(id).add(obj);
      return obj;
    },
    markReady: () => paramsLoaded.then(() => readyResolve(true)),
    spec: () => Object.fromEntries(Object.entries(params).map(([k, v]) => [k, { ...v, value: values[k] }])),
    values: () => ({ ...values }),
    set(v) {
      for (const [k, x] of Object.entries(v)) if (k in values) values[k] = x;
      apply({ ...values });
    },
    frame() { renderView(); },
    // Novel views: {dx, dy, dz} camera-local metres, {yaw, pitch} degrees. null restores the authored view.
    setView(v) { viewOffset = v; },
    // Beauty frame with every light, environment light and fog switched off. Lit materials go dark; anything still
    // bright has its lighting painted in (unlit/emissive textures). Used by score.py's baked-lighting check.
    lightsOffPixels() {
      const saved = [];
      scene.traverse((o) => { if (o.isLight) { saved.push([o, o.intensity]); o.intensity = 0; } });
      const env = scene.environment, fog = scene.fog, bgi = scene.backgroundIntensity;
      scene.environment = null; scene.fog = null;
      try { return api.pixels(); } finally {
        for (const [o, v] of saved) o.intensity = v;
        scene.environment = env; scene.fog = fog; if (bgi !== undefined) scene.backgroundIntensity = bgi;
        renderView();
      }
    },
    // Linear view-space depth (metres along the view axis) per pixel, Float32 base64; 0 where nothing was drawn.
    depthPixels() {
      drawIds({}, true, true);
      const w = depthTarget.width, h = depthTarget.height, f4 = new Float32Array(w * h * 4);
      renderer.readRenderTargetPixels(depthTarget, 0, 0, w, h, f4);
      const f1 = new Float32Array(w * h); for (let i = 0; i < w * h; i++) f1[i] = f4[i * 4];
      const b = new Uint8Array(f1.buffer); let s = ''; const CH = 0x8000;
      for (let i = 0; i < b.length; i += CH) s += String.fromCharCode.apply(null, b.subarray(i, i + CH));
      renderView();
      return { w, h, data: btoa(s), flipY: true };
    },
    // Beauty frame -> RGBA bytes (base64), read in the same task so preserveDrawingBuffer is not needed.
    pixels(skipRender = false) {
      if (!skipRender) renderView();
      const gl = renderer.getContext();
      const w = gl.drawingBufferWidth, h = gl.drawingBufferHeight;
      const buf = new Uint8Array(w * h * 4);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, buf);
      let s = ''; const CH = 0x8000;
      for (let i = 0; i < buf.length; i += CH) s += String.fromCharCode.apply(null, buf.subarray(i, i + CH));
      return { w, h, data: btoa(s), flipY: true };
    },
    // Which visible pixels are back faces (R = front, G = back, black = nothing drawn). Look-around checks use it to
    // find shells seen from behind.
    facingPixels() {
      drawIds({}, true, 'facing');
      const w = idTarget.width, h = idTarget.height, buf = new Uint8Array(w * h * 4);
      renderer.readRenderTargetPixels(idTarget, 0, 0, w, h, buf);
      let s = ''; const CH = 0x8000;
      for (let i = 0; i < buf.length; i += CH) s += String.fromCharCode.apply(null, buf.subarray(i, i + CH));
      renderView();
      return { w, h, data: btoa(s), flipY: true };
    },
    // Capture mode: move the frozen clock (seconds), for motion checks. Scenes must read dream.time() every frame.
    setTime(t) { frozenT = t; },
    showIds(indexMap) { if (hud) hud.style.visibility = 'hidden'; drawIds(indexMap); },
    // ID pass read straight from the GPU (exact codes; screenshots can be color-managed)
    idPixels(indexMap) {
      drawIds(indexMap, true);
      const w = idTarget.width, h = idTarget.height, buf = new Uint8Array(w * h * 4);
      renderer.readRenderTargetPixels(idTarget, 0, 0, w, h, buf);
      let s = ''; const CH = 0x8000;
      for (let i = 0; i < buf.length; i += CH) s += String.fromCharCode.apply(null, buf.subarray(i, i + CH));
      renderView();
      return { w, h, data: btoa(s), flipY: true };
    },
    restore() { if (hud) hud.style.visibility = ''; render(); },
    elementIds: () => [...elements.keys()],
    camera: () => withView(() => ({ fov_y_deg: camera.fov, aspect: camera.aspect, position: camera.getWorldPosition(new THREE.Vector3()).toArray(),
                     quaternion: camera.getWorldQuaternion(new THREE.Quaternion()).toArray(), near: camera.near, far: camera.far, view_offset: viewOffset })),
  };
  window.__dream = api;
  return api;
}
