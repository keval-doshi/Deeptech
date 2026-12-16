/* Startup Map: a tilted 3D India with one glowing pin per city.
 * The list beside the map is the accessible way in: every pin is also a button there,
 * and it is all that is shown when the browser can't draw 3D (no WebGL). */
import {
  WebGLRenderer, Scene, PerspectiveCamera, HemisphereLight, DirectionalLight, Group, Shape, Path,
  ExtrudeGeometry, MeshStandardMaterial, MeshBasicMaterial, Mesh, BufferGeometry, Float32BufferAttribute,
  LineSegments, LineBasicMaterial, CylinderGeometry, SphereGeometry, RingGeometry, CircleGeometry,
  CanvasTexture, Sprite, SpriteMaterial, AdditiveBlending, Raycaster, Vector2, Vector3, Spherical, TOUCH, OrbitControls,
} from '../vendor/three-0.187.0/three-map.js';

const { api, escape, icon } = window.DTI;
const root = document.querySelector('[data-startup-map]');

// Map units are degrees of latitude; longitude is squeezed so shapes keep their real proportions.
const LON0 = 82.8;
const LAT0 = 22.4;
const KX = Math.cos((LAT0 * Math.PI) / 180);
const DEPTH = 0.42;          // height of the raised states
const SAFFRON = 0xff7a1a;
const APPROX = 0xd8d8d2;     // pins placed at a state's centre (city not recognised)
const SELECTED = 0xffffff;
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;
const coarse = matchMedia('(pointer: coarse)').matches;

const toX = (lng) => (lng - LON0) * KX;
const toZ = (lat) => -(lat - LAT0);
const plural = (n, word, many = `${word}s`) => `${n} ${n === 1 ? word : many}`;
const safeColor = (c) => (/^#[0-9a-f]{3,8}$/i.test(c || '') ? c : '#87877f');
const ease = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);

if (root) start(root);

async function start(root) {
  root.classList.remove('no-script');
  const stage = root.querySelector('[data-map-stage]');
  const panel = root.querySelector('[data-map-panel]');
  const summary = root.querySelector('[data-map-summary]');
  const form = root.querySelector('[data-map-filters]');
  const tip = root.querySelector('[data-map-tip]');
  const labelsEl = root.querySelector('[data-map-labels]');
  const params = new URLSearchParams(location.search);
  if (params.get('category')) form.category.value = params.get('category');
  form.raising.checked = params.get('raising') === '1';

  let data = { places: [], placed: 0, unplaced: 0, total: 0 };
  let selected = null;      // { type: 'place', key } | { type: 'state', name }
  let view = null;          // the 3D view, or null when WebGL isn't available

  // ---------- list panel ----------
  const startupItem = (s, showCity) => `
    <li><a class="map-startup" href="${escape(s.url)}">
      ${s.logo_url ? `<span class="logo-tile sm"><img src="${escape(s.logo_url)}" alt="" loading="lazy"></span>`
                   : `<span class="logo-tile sm" style="background:${safeColor(s.category.color)}" aria-hidden="true">${escape(s.initials)}</span>`}
      <span class="map-startup-body">
        <strong>${escape(s.name)}</strong>
        <span class="map-startup-tagline">${escape(s.tagline)}</span>
        <span class="map-startup-meta">
          <span class="map-cat"><i style="background:${safeColor(s.category.color)}"></i>${escape(s.category.name)}</span>
          ${showCity ? `<span>${icon('map-pin')} ${escape(s.city)}</span>` : ''}
          ${s.raising ? `<span class="badge badge-success">Raising${s.stage ? ' · ' + escape(s.stage) : ''}</span>` : ''}
          ${s.promoted_rank ? `<span class="badge map-promoted">${icon('crown')} #${s.promoted_rank}</span>` : ''}
        </span>
      </span>
    </a></li>`;

  function renderOverview() {
    const n = data.places.length;
    const most = Math.max(1, ...data.places.map((p) => p.count));
    panel.innerHTML = `
      <div class="map-panel-head">
        <h2 tabindex="-1">Startups by city</h2>
        <p>${n ? `${plural(data.placed, 'startup')} in ${plural(n, 'place')}. Pick one to see who's there.` : 'No startups match these filters yet.'}</p>
      </div>
      ${n ? `<ol class="map-city-list">${data.places.map((p) => `
        <li><button type="button" data-place="${escape(p.key)}">
          <span class="map-city-name">${escape(p.name)}${p.precision === 'state' ? ' <em>(state)</em>' : ''}</span>
          <span class="map-city-state">${p.precision === 'city' ? escape(p.state) : 'City not recognised'}</span>
          <span class="map-city-count" aria-label="${plural(p.count, 'startup')}">${p.count}</span>
          <span class="map-city-bar" aria-hidden="true"><i style="width:${Math.max(4, Math.round((100 * p.count) / most))}%"></i></span>
        </button></li>`).join('')}</ol>` : ''}
      ${data.unplaced ? `<p class="map-note">${icon('info')} ${plural(data.unplaced, 'startup')} couldn't be placed because their city wasn't recognised.</p>` : ''}`;
  }

  function renderPlace(p) {
    const extra = p.also.length ? ` · includes ${p.also.map(escape).join(', ')}` : '';
    panel.innerHTML = `
      <div class="map-panel-head">
        <button type="button" class="map-back" data-clear>${icon('arrow-left')} All cities</button>
        <h2 tabindex="-1">${escape(p.name)}</h2>
        <p>${p.precision === 'city' ? escape(p.state) + ' · ' : 'Shown at the state centre · '}${plural(p.count, 'startup')}${p.raising ? ` · ${p.raising} raising` : ''}${extra}</p>
      </div>
      <ul class="map-startups">${p.startups.map((s) => startupItem(s, p.also.length > 0 || p.precision === 'state')).join('')}</ul>`;
  }

  function renderState(name) {
    const places = data.places.filter((p) => p.state === name);
    const startups = places.flatMap((p) => p.startups);
    panel.innerHTML = `
      <div class="map-panel-head">
        <button type="button" class="map-back" data-clear>${icon('arrow-left')} All cities</button>
        <h2 tabindex="-1">${escape(name)}</h2>
        <p>${startups.length ? `${plural(startups.length, 'startup')} in ${plural(places.length, 'place')}` : 'No startups listed here yet.'}</p>
      </div>
      ${startups.length ? `<ul class="map-startups">${startups.map((s) => startupItem(s, true)).join('')}</ul>` : ''}`;
  }

  function renderPanel() {
    const place = selected?.type === 'place' && data.places.find((p) => p.key === selected.key);
    if (place) renderPlace(place);
    else if (selected?.type === 'state') renderState(selected.name);
    else { selected = null; renderOverview(); }
    panel.scrollTop = 0;
  }

  function syncUrl() {
    const q = new URLSearchParams();
    if (form.category.value) q.set('category', form.category.value);
    if (form.raising.checked) q.set('raising', '1');
    if (selected?.type === 'place') q.set('place', selected.key);
    if (selected?.type === 'state') q.set('state', selected.name);
    history.replaceState(null, '', `${location.pathname}${q.toString() ? '?' + q : ''}`);
  }

  function select(next, { fly = true, focusPanel = false } = {}) {
    selected = next;
    renderPanel();
    view?.highlight(selected, fly);
    syncUrl();
    if (focusPanel) panel.querySelector('h2')?.focus();
  }

  panel.addEventListener('click', (e) => {
    const placeBtn = e.target.closest('[data-place]');
    if (placeBtn) select({ type: 'place', key: placeBtn.dataset.place }, { focusPanel: true });
    if (e.target.closest('[data-clear]')) select(null, { focusPanel: true });
  });
  root.addEventListener('keydown', (e) => { if (e.key === 'Escape' && selected) select(null); });

  // ---------- data ----------
  let request = null;        // only the latest filter change may update the page
  async function load() {
    const q = new URLSearchParams();
    if (form.category.value) q.set('category', form.category.value);
    if (form.raising.checked) q.set('raising', '1');
    request?.abort();
    const mine = (request = new AbortController());
    root.classList.add('is-loading');
    try {
      const next = await api(`${root.dataset.endpoint}?${q}`, { signal: mine.signal });
      if (mine !== request) return;
      data = next;
      const cities = data.places.filter((p) => p.precision === 'city').length;
      summary.textContent = data.places.length
        ? `${plural(data.placed, 'startup')} across ${plural(cities, 'city', 'cities')}`
        : 'No startups match these filters';
    } catch (err) {
      if (mine !== request || err.name === 'AbortError') return;
      data = { places: [], placed: 0, unplaced: 0, total: 0 };
      panel.innerHTML = `<div class="state error">${icon('alert')}<p>${escape(err.message)}</p></div>`;
      root.classList.remove('is-loading');
      return;
    }
    root.classList.remove('is-loading');
    if (selected?.type === 'place' && !data.places.some((p) => p.key === selected.key)) selected = null;
    renderPanel();
    view?.setPlaces(data.places, selected);
    syncUrl();
  }
  form.addEventListener('change', load);
  form.addEventListener('submit', (e) => e.preventDefault());

  // ---------- 3D view ----------
  const statesPromise = fetch(root.dataset.states).then((r) => {
    if (!r.ok) throw new Error('Map shapes could not be loaded.');
    return r.json();
  });
  if (params.get('place')) selected = { type: 'place', key: params.get('place') };
  else if (params.get('state')) selected = { type: 'state', name: params.get('state') };

  await load();
  try {
    view = createView(stage, tip, labelsEl, await statesPromise, {
      // A click on empty sea clears the selection but leaves the camera where the user put it.
      onPick: (picked) => { if (picked || selected) select(picked, { fly: !!picked }); },
    });
    view.setPlaces(data.places, selected);
    view.highlight(selected, false);
    root.classList.add('has-map');
    if (selected) renderPanel();
    root.querySelectorAll('[data-map-zoom]').forEach((b) => b.addEventListener('click', () => view.zoom(b.dataset.mapZoom)));
  } catch (err) {
    console.warn('3D map unavailable:', err);
    root.classList.add('no-webgl');
    stage.querySelector('[data-map-fallback]').hidden = false;
  }
  stage.querySelector('[data-map-loading]')?.remove();
  stage.setAttribute('aria-label', `3D map of India with ${plural(data.placed, 'startup')}. Use the list to explore them.`);
}

function createView(stage, tip, labelsEl, shapes, { onPick }) {
  // three.js needs WebGL 2; ask first, so browsers without it get the list quietly.
  if (!document.createElement('canvas').getContext('webgl2')) throw new Error('WebGL 2 is not available.');
  const canvasHost = stage.querySelector('[data-map-canvas]');
  const renderer = new WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'high-performance' });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setClearColor(0x000000, 0);
  canvasHost.appendChild(renderer.domElement);

  const scene = new Scene();
  const camera = new PerspectiveCamera(34, 1, 0.1, 400);
  scene.add(new HemisphereLight(0xffffff, 0x0b0b0b, 1.5));
  const sun = new DirectionalLight(0xffffff, 1.7);
  sun.position.set(-18, 40, 26);
  scene.add(sun);

  // ---------- India ----------
  const land = new Group();
  scene.add(land);
  const stateMeshes = [];
  const stateInfo = new Map();     // name -> { mesh, material, centre, radius }
  const sideMaterial = new MeshStandardMaterial({ color: 0x121212, roughness: 0.9, metalness: 0.05 });
  const edgeCount = new Map();
  const edges = [];
  const scale = shapes.scale;

  shapes.states.forEach((state, i) => {
    const polys = [];
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const poly of state.polygons) {
      const rings = poly.map((flat) => {
        const pts = [];
        for (let j = 0; j < flat.length; j += 2) {
          const x = toX(flat[j] / scale);
          const y = flat[j + 1] / scale - LAT0;   // shape space: north is +y
          pts.push([x, y]);
          minX = Math.min(minX, x); maxX = Math.max(maxX, x); minY = Math.min(minY, y); maxY = Math.max(maxY, y);
        }
        // Remember every border segment: shared ones are internal borders, the rest the coastline/frontier.
        for (let j = 0; j < flat.length; j += 2) {
          const k = (j + 2) % flat.length;
          const a = `${flat[j]},${flat[j + 1]}`, b = `${flat[k]},${flat[k + 1]}`;
          const key = a < b ? `${a}|${b}` : `${b}|${a}`;
          if (!edgeCount.has(key)) edges.push([pts[j / 2], pts[k / 2], key]);
          edgeCount.set(key, (edgeCount.get(key) || 0) + 1);
        }
        return pts;
      });
      const shape = new Shape(rings[0].map(([x, y]) => new Vector2(x, y)));
      rings.slice(1).forEach((hole) => shape.holes.push(new Path(hole.map(([x, y]) => new Vector2(x, y)))));
      polys.push(shape);
    }
    const geometry = new ExtrudeGeometry(polys, { depth: DEPTH, bevelEnabled: false, curveSegments: 1 });
    const shade = 0x24 + ((i * 7) % 11);
    const base = (shade << 16) | (shade << 8) | shade;
    const top = new MeshStandardMaterial({ color: base, roughness: 0.82, metalness: 0.08 });
    const mesh = new Mesh(geometry, [top, sideMaterial]);
    mesh.rotation.x = -Math.PI / 2;
    mesh.userData = { state: state.name, base };
    land.add(mesh);
    stateMeshes.push(mesh);
    stateInfo.set(state.name, {
      mesh, material: top, base,
      centre: new Vector3((minX + maxX) / 2, 0, -(minY + maxY) / 2),
      radius: Math.max(maxX - minX, maxY - minY),
    });
  });

  const outline = [], inner = [];
  for (const [[ax, ay], [bx, by], key] of edges) {
    (edgeCount.get(key) > 1 ? inner : outline).push(ax, DEPTH + 0.004, -ay, bx, DEPTH + 0.004, -by);
  }
  const lines = (arr, color, opacity, y = 0) => {
    const g = new BufferGeometry();
    g.setAttribute('position', new Float32BufferAttribute(arr, 3));
    const l = new LineSegments(g, new LineBasicMaterial({ color, transparent: true, opacity }));
    l.position.y = y;
    land.add(l);
    return l;
  };
  lines(inner, 0xffffff, 0.16);
  lines(outline, SAFFRON, 0.95);
  lines(outline, SAFFRON, 0.3, -DEPTH + 0.01);   // the same frontier at ground level, for depth

  // Soft glow on the "ground" under India, with a faint dot grid.
  const tex = document.createElement('canvas');
  tex.width = tex.height = 512;
  const ctx = tex.getContext('2d');
  const grad = ctx.createRadialGradient(256, 256, 10, 256, 256, 256);
  grad.addColorStop(0, 'rgba(255,122,26,0.16)');
  grad.addColorStop(0.55, 'rgba(255,122,26,0.04)');
  grad.addColorStop(1, 'rgba(255,122,26,0)');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, 512, 512);
  ctx.fillStyle = 'rgba(255,255,255,0.10)';
  for (let x = 8; x < 512; x += 16) for (let y = 8; y < 512; y += 16) {
    const d = Math.hypot(x - 256, y - 256);
    if (d < 250) { ctx.globalAlpha = 1 - d / 250; ctx.fillRect(x, y, 1.6, 1.6); }
  }
  const ground = new Mesh(new CircleGeometry(36, 64),
    new MeshBasicMaterial({ map: new CanvasTexture(tex), transparent: true, depthWrite: false }));
  ground.rotation.x = -Math.PI / 2;
  ground.position.y = -0.02;
  scene.add(ground);

  // ---------- pins ----------
  const pins = new Group();
  scene.add(pins);
  const beamGeo = new CylinderGeometry(0.055, 0.055, 1, 12, 1, true);
  beamGeo.translate(0, 0.5, 0);
  const headGeo = new SphereGeometry(0.17, 20, 14);
  const haloGeo = new RingGeometry(0.2, 0.32, 32);
  haloGeo.rotateX(-Math.PI / 2);
  const hitGeo = new CylinderGeometry(0.5, 0.5, 1, 8);
  hitGeo.translate(0, 0.5, 0);
  const glowCanvas = document.createElement('canvas');
  glowCanvas.width = glowCanvas.height = 64;
  const gctx = glowCanvas.getContext('2d');
  const glowGrad = gctx.createRadialGradient(32, 32, 0, 32, 32, 32);
  glowGrad.addColorStop(0, 'rgba(255,255,255,0.9)');
  glowGrad.addColorStop(0.25, 'rgba(255,255,255,0.35)');
  glowGrad.addColorStop(1, 'rgba(255,255,255,0)');
  gctx.fillStyle = glowGrad;
  gctx.fillRect(0, 0, 64, 64);
  const glowTexture = new CanvasTexture(glowCanvas);
  const glows = {};
  const glowMaterial = (color) => (glows[color] ||= new SpriteMaterial({
    map: glowTexture, color, transparent: true, depthWrite: false, blending: AdditiveBlending,
  }));
  const mats = {};
  const material = (color, opacity) => {
    const key = `${color}:${opacity}`;
    if (!mats[key]) mats[key] = new MeshBasicMaterial({ color, transparent: opacity < 1, opacity, depthWrite: opacity >= 1 });
    return mats[key];
  };
  let pinList = [];               // { place, group, beam, head, halo, hit, height }
  const hitMeshes = [];

  function setPlaces(places, current) {
    pins.clear();
    hitMeshes.length = 0;
    const max = Math.max(1, ...places.map((p) => p.count));
    pinList = places.map((place) => {
      const height = 0.55 + 2.8 * Math.sqrt(place.count / max);
      const color = place.precision === 'city' ? SAFFRON : APPROX;
      const group = new Group();
      group.position.set(toX(place.lng), DEPTH, toZ(place.lat));
      const beam = new Mesh(beamGeo, material(color, 0.85));
      beam.scale.y = height;
      const head = new Mesh(headGeo, material(color, 1));
      head.position.y = height;
      const halo = new Mesh(haloGeo, material(color, 0.45));
      halo.position.y = 0.006;
      const glow = new Sprite(glowMaterial(color));
      glow.position.y = height;
      const hit = new Mesh(hitGeo, material(0x000000, 0));
      hit.scale.y = height + 0.6;
      hit.visible = false;          // raycast only
      hit.userData.place = place;
      group.add(beam, head, halo, glow, hit);
      pins.add(group);
      hitMeshes.push(hit);
      return { place, group, beam, head, halo, glow, color, height, label: null };
    });
    labelsEl.innerHTML = '';
    highlight(current, false);
    if (!reducedMotion) growPins();
    requestRender();
  }

  // ---------- camera ----------
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  controls.rotateSpeed = 0.55;
  controls.zoomSpeed = 0.9;
  controls.screenSpacePanning = false;
  controls.minPolarAngle = 0.05;
  controls.maxPolarAngle = 1.2;
  controls.minDistance = 5;
  if (coarse) {
    // One finger keeps scrolling the page; two fingers rotate and zoom the map.
    controls.touches = { ONE: null, TWO: TOUCH.DOLLY_ROTATE };
    renderer.domElement.style.touchAction = 'pan-y';
  }
  const home = { target: new Vector3(0, 0, 1.8), polar: 0.86, azimuth: 0, distance: 40 };

  function fitDistance() {
    const vfov = (camera.fov * Math.PI) / 180;
    const hfov = 2 * Math.atan(Math.tan(vfov / 2) * camera.aspect);
    const byWidth = (27.5 / 2) * 1.05 / Math.tan(hfov / 2);
    const byHeight = (30.5 * Math.cos(home.polar) / 2 + 2) * 1.04 / Math.tan(vfov / 2);
    return Math.max(byWidth, byHeight);
  }
  function placeCamera(target, polar, azimuth, distance) {
    const offset = new Vector3().setFromSpherical(new Spherical(distance, polar, azimuth));
    camera.position.copy(target).add(offset);
    controls.target.copy(target);
    camera.lookAt(target);
  }

  let flight = null;
  function flyTo(target, distance) {
    const fromTarget = controls.target.clone();
    const offset = camera.position.clone().sub(controls.target);
    const spherical = new Spherical().setFromVector3(offset);
    const toDistance = distance ?? spherical.radius;
    if (reducedMotion) {
      placeCamera(target, spherical.phi, spherical.theta, toDistance);
      requestRender();
      return;
    }
    flight = { start: performance.now(), duration: 700, fromTarget, toTarget: target.clone(),
               fromDistance: spherical.radius, toDistance, phi: spherical.phi, theta: spherical.theta };
    requestRender();
  }

  controls.maxTargetRadius = 17;     // the point the camera circles stays over the subcontinent
  controls.addEventListener('change', requestRender);
  controls.addEventListener('start', () => { flight = null; });

  function zoom(direction) {
    const offset = camera.position.clone().sub(controls.target);
    if (direction === 'reset') {
      flyTo(home.target, fitDistance());
      return;
    }
    const factor = direction === 'in' ? 0.72 : 1.38;
    const d = Math.max(controls.minDistance, Math.min(controls.maxDistance, offset.length() * factor));
    flyTo(controls.target.clone(), d);
  }

  // ---------- highlight & selection ----------
  let hover = null;               // { type, key|name }
  let current = null;

  function paint() {
    for (const pin of pinList) {
      const isSel = current?.type === 'place' && current.key === pin.place.key;
      const isHover = hover?.type === 'place' && hover.key === pin.place.key;
      const color = isSel ? SELECTED : pin.color;
      pin.head.material = material(color, 1);
      pin.beam.material = material(color, isSel ? 1 : 0.85);
      pin.halo.material = material(color, isSel || isHover ? 0.8 : 0.45);
      pin.glow.material = glowMaterial(color);
      pin.focus = isSel ? 1.45 : isHover ? 1.25 : 1;
    }
    for (const [name, info] of stateInfo) {
      const isSel = current?.type === 'state' && current.name === name;
      const isHover = hover?.type === 'state' && hover.name === name;
      info.material.color.setHex(isSel ? 0x4a2a12 : isHover ? 0x3a3a3a : info.base);
      info.material.emissive.setHex(isSel ? 0x2a1000 : 0x000000);
    }
    requestRender();
  }

  function highlight(next, fly) {
    current = next;
    paint();
    if (!fly || !next) {
      if (fly && !next) flyTo(home.target, fitDistance());
      return;
    }
    if (next.type === 'place') {
      const pin = pinList.find((p) => p.place.key === next.key);
      if (pin) {
        const d = camera.position.distanceTo(controls.target);
        flyTo(new Vector3(pin.group.position.x, 0, pin.group.position.z + 0.6), Math.min(d, 22));
      }
    } else {
      const info = stateInfo.get(next.name);
      if (info) flyTo(info.centre.clone(), Math.max(14, Math.min(info.radius * 3.4, fitDistance())));
    }
  }

  // ---------- labels ----------
  const projected = new Vector3();
  function updateLabels(rect) {
    const wanted = new Set();
    if (current?.type === 'place') wanted.add(current.key);
    if (hover?.type === 'place') wanted.add(hover.key);
    const ranked = [...pinList].sort((a, b) => b.place.count - a.place.count);
    const topCount = rect.width < 560 ? 5 : 9;
    ranked.slice(0, topCount).forEach((p) => wanted.add(p.place.key));
    const placed = [];
    const order = [...wanted].map((k) => pinList.find((p) => p.place.key === k)).filter(Boolean);
    for (const pin of pinList) if (pin.label && !wanted.has(pin.place.key)) pin.label.hidden = true;
    for (const pin of order) {
      if (!pin.label) {
        pin.label = document.createElement('span');
        pin.label.className = 'map-label';
        pin.label.innerHTML = `${escape(pin.place.name)}<b>${pin.place.count}</b>`;
        labelsEl.appendChild(pin.label);
      }
      projected.set(pin.group.position.x, pin.group.position.y + pin.height * pin.group.scale.y + 0.35, pin.group.position.z)
        .project(camera);
      const x = (projected.x + 1) / 2 * rect.width;
      const y = (1 - projected.y) / 2 * rect.height;
      const w = 14 + pin.place.name.length * 7.2 + 20, h = 24;
      const box = [x - w / 2, y - h, x + w / 2, y];
      const important = current?.key === pin.place.key || hover?.key === pin.place.key;
      const clash = placed.some((b) => !(box[2] < b[0] || box[0] > b[2] || box[3] < b[1] || box[1] > b[3]));
      const off = projected.z > 1 || x < 0 || x > rect.width || y < 0 || y > rect.height;
      pin.label.hidden = off || (clash && !important);
      pin.label.classList.toggle('is-active', important);
      if (!pin.label.hidden) {
        placed.push(box);
        pin.label.style.transform = `translate(${x.toFixed(1)}px, ${(y - 4).toFixed(1)}px) translate(-50%, -100%)`;
      }
    }
  }

  // ---------- picking ----------
  const raycaster = new Raycaster();
  const pointer = new Vector2();
  function pick(clientX, clientY) {
    const rect = renderer.domElement.getBoundingClientRect();
    pointer.set(((clientX - rect.left) / rect.width) * 2 - 1, -((clientY - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(pointer, camera);
    const pinHit = raycaster.intersectObjects(hitMeshes, false)[0];
    if (pinHit) return { type: 'place', key: pinHit.object.userData.place.key, place: pinHit.object.userData.place };
    const stateHit = raycaster.intersectObjects(stateMeshes, false)[0];
    if (stateHit) return { type: 'state', name: stateHit.object.userData.state };
    return null;
  }

  const counts = () => {
    const byState = new Map();
    for (const p of pinList) byState.set(p.place.state, (byState.get(p.place.state) || 0) + p.place.count);
    return byState;
  };
  function showTip(hit, clientX, clientY) {
    if (!hit) { tip.hidden = true; return; }
    const rect = stage.getBoundingClientRect();
    if (hit.type === 'place') {
      const p = hit.place;
      tip.innerHTML = `<strong>${escape(p.name)}</strong> ${p.precision === 'city' ? escape(p.state) : '(state centre)'}<br>${plural(p.count, 'startup')}${p.raising ? ` · ${p.raising} raising` : ''}`;
    } else {
      const n = counts().get(hit.name) || 0;
      tip.innerHTML = `<strong>${escape(hit.name)}</strong><br>${n ? plural(n, 'startup') : 'No startups yet'}`;
    }
    tip.hidden = false;
    tip.style.transform = `translate(${clientX - rect.left + 14}px, ${clientY - rect.top + 14}px)`;
  }

  let down = null;
  let hoverFrame = 0;
  const canvas = renderer.domElement;
  canvas.addEventListener('pointerdown', (e) => { down = { x: e.clientX, y: e.clientY, t: performance.now() }; });
  canvas.addEventListener('pointerup', (e) => {
    if (!down) return;
    const moved = Math.hypot(e.clientX - down.x, e.clientY - down.y);
    const quick = performance.now() - down.t < 600;
    down = null;
    if (moved > 6 || !quick) return;
    const hit = pick(e.clientX, e.clientY);
    onPick(hit ? (hit.type === 'place' ? { type: 'place', key: hit.key } : { type: 'state', name: hit.name }) : null);
  });
  canvas.addEventListener('pointermove', (e) => {
    if (e.pointerType !== 'mouse' || hoverFrame) return;
    hoverFrame = requestAnimationFrame(() => {
      hoverFrame = 0;
      if (e.buttons) { showTip(null); return; }
      const hit = pick(e.clientX, e.clientY);
      const changed = JSON.stringify(hit && { t: hit.type, k: hit.key || hit.name }) !== JSON.stringify(hover && { t: hover.type, k: hover.key || hover.name });
      hover = hit && (hit.type === 'place' ? { type: 'place', key: hit.key } : { type: 'state', name: hit.name });
      canvas.style.cursor = hit ? 'pointer' : 'grab';
      showTip(hit, e.clientX, e.clientY);
      if (changed) paint();
    });
  });
  canvas.addEventListener('pointerleave', () => { hover = null; showTip(null); paint(); });

  // ---------- intro animation ----------
  // The first load raises the states, then the pins; later filter changes only regrow the pins.
  let intro = null;
  function growPins() {
    if (intro && !intro.land) return;          // the opening animation grows them anyway
    intro = { start: performance.now(), land: 1 };
  }
  if (!reducedMotion) { land.scale.y = 0.02; intro = { start: performance.now(), land: 0 }; }

  // ---------- render loop (only while something moves) ----------
  let frame = 0;
  let size = { width: 0, height: 0 };
  function requestRender() { if (!frame) frame = requestAnimationFrame(render); }
  function render(now = performance.now()) {
    frame = 0;
    let busy = controls.update();
    if (flight) {
      const t = Math.min(1, (now - flight.start) / flight.duration);
      const k = ease(t);
      const target = flight.fromTarget.clone().lerp(flight.toTarget, k);
      placeCamera(target, flight.phi, flight.theta, flight.fromDistance + (flight.toDistance - flight.fromDistance) * k);
      if (t >= 1) flight = null;
      busy = true;
    }
    if (intro) {
      const t = (now - intro.start) / 900;
      const delay = intro.land ? 0 : 0.55;
      const stagger = Math.min(0.015, 0.6 / Math.max(1, pinList.length));
      if (!intro.land) land.scale.y = 0.02 + 0.98 * ease(Math.min(1, t));
      pinList.forEach((pin, i) => {
        const pt = Math.max(0, Math.min(1, (t - delay - i * stagger) * 2.2));
        pin.group.scale.set(1, Math.max(0.001, ease(pt)), 1);
        pin.group.position.y = DEPTH * land.scale.y;
      });
      if (t > delay + 0.5 + pinList.length * stagger) {
        intro = null;
        land.scale.y = 1;
        pinList.forEach((pin) => { pin.group.scale.set(1, 1, 1); pin.group.position.y = DEPTH; });
      }
      busy = true;
    }
    // Keep pin heads readable at every zoom level.
    const dist = camera.position.distanceTo(controls.target);
    const s = Math.max(0.55, Math.min(1.6, dist / 34));
    for (const pin of pinList) {
      const f = s * (pin.focus || 1);
      pin.head.scale.setScalar(f);
      pin.halo.scale.setScalar(f);
      pin.glow.scale.setScalar(1.3 * f);
    }
    renderer.render(scene, camera);
    updateLabels(size);
    if (busy) requestRender();
  }

  function resize() {
    const rect = canvasHost.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const first = !size.width;
    size = { width: rect.width, height: rect.height };
    renderer.setSize(rect.width, rect.height, false);
    camera.aspect = rect.width / rect.height;
    camera.updateProjectionMatrix();
    controls.maxDistance = fitDistance() * 1.7;
    if (first) placeCamera(home.target, home.polar, home.azimuth, fitDistance());
    requestRender();
  }
  new ResizeObserver(resize).observe(canvasHost);
  resize();
  document.addEventListener('visibilitychange', () => { if (!document.hidden) requestRender(); });

  return { setPlaces, highlight, zoom };
}
