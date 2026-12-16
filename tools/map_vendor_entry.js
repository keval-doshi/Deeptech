// Entry for the Startup Map's three.js bundle: only the pieces static/js/startup-map.js imports.
// Rebuild after changing that import list (three 0.187.0, esbuild 0.28):
//   npm install three@0.187.0 esbuild@0.28.2   (in any scratch folder)
//   npx esbuild tools/map_vendor_entry.js --bundle --format=esm --minify --legal-comments=none \
//     --outfile=static/vendor/three-0.187.0/three-map.js
// Keep the version in the folder name: static files are cached for a week in production.
export {
  WebGLRenderer, Scene, PerspectiveCamera, HemisphereLight, DirectionalLight, Group, Shape, Path,
  ExtrudeGeometry, MeshStandardMaterial, MeshBasicMaterial, Mesh, BufferGeometry, Float32BufferAttribute,
  LineSegments, LineBasicMaterial, CylinderGeometry, SphereGeometry, RingGeometry, CircleGeometry,
  CanvasTexture, Sprite, SpriteMaterial, AdditiveBlending, Raycaster, Vector2, Vector3, Spherical, TOUCH,
} from 'three';
export { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
