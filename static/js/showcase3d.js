/* InkPro: the 3D views in the homepage's service cards.
 *
 * An ES module, imported by showcase.js once the section is near the
 * viewport, and only on devices that pass its capability gate.
 *
 * One WebGL renderer, off-screen, draws each visible card's scene and copies
 * it into a plain 2D canvas inside that card. A browser allows only a
 * handful of WebGL contexts, so ten WebGL canvases would not do; and because
 * each picture lives inside its card, it scrolls with the card on the
 * compositor, never a frame behind. Each card gets its own scene and camera,
 * built shortly before it scrolls in and drawn only while it is on screen.
 *
 * Every scene is procedural (shapes, canvas-drawn prints, the InkPro logo)
 * except the car, a glTF built by `manage.py build_car_model`.
 *
 * The homepage hero (templates/inkpro3d/_hero.html) shows the same scenes,
 * one service at a time, so a service looks the same at the top of the page
 * as in its card. The hero's picker (hero.js) says which service is on show;
 * the hero keeps its own copy of each scene (an object can only be in one
 * scene), built the first time it is shown, and follows the cards' choices.
 *
 * The page and this module talk only through window events; see showcase.js.
 */

import * as THREE from 'three';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { MeshoptDecoder } from 'three/addons/libs/meshopt_decoder.module.js';
import { DecalGeometry } from 'three/addons/geometries/DecalGeometry.js';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';

// The hero and a card can both load the car: fetch its file once.
THREE.Cache.enabled = true;

const TAU = Math.PI * 2;
const DISPLAY_FONT = '"Archivo Black", "Arial Black", sans-serif';
const damp = (current, target, lambda, dt) => THREE.MathUtils.damp(current, target, lambda, dt);
const easeOut = (p) => 1 - Math.pow(1 - p, 3);

/** Near-black or white, whichever reads on `hex`. */
function inkOn(hex) {
  const c = new THREE.Color(hex);
  const luminance = 0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b; // linear
  return luminance > 0.25 ? '#111111' : '#ffffff';
}

function canvasTexture(width, height, draw, renderer) {
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = Math.min(8, renderer.capabilities.getMaxAnisotropy());
  texture.redraw = (...args) => {
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, width, height);
    draw(ctx, width, height, ...args);
    texture.needsUpdate = true;
  };
  return texture;
}

/** Largest font size (px) at which `text` fits `maxWidth`, up to `size`. */
function fitFont(ctx, text, maxWidth, size, family = DISPLAY_FONT) {
  let px = size;
  do {
    ctx.font = `${px}px ${family}`;
    if (ctx.measureText(text).width <= maxWidth) break;
    px -= 4;
  } while (px > 12);
  return px;
}

/** Draws `image` into a box, contained and centred. */
function drawContained(ctx, image, x, y, w, h) {
  if (!image || !image.width) return;
  const scale = Math.min(w / image.width, h / image.height);
  const dw = image.width * scale;
  const dh = image.height * scale;
  ctx.drawImage(image, x + (w - dw) / 2, y + (h - dh) / 2, dw, dh);
}

/** A soft round shadow for objects to sit on: no shadow maps needed. */
function contactShadow(width, depth, opacity = 0.55) {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 128;
  const ctx = canvas.getContext('2d');
  const gradient = ctx.createRadialGradient(64, 64, 0, 64, 64, 64);
  gradient.addColorStop(0, 'rgba(0,0,0,1)');
  gradient.addColorStop(0.55, 'rgba(0,0,0,0.45)');
  gradient.addColorStop(1, 'rgba(0,0,0,0)');
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, 128, 128);
  const mesh = new THREE.Mesh(
    new THREE.PlaneGeometry(width, depth),
    new THREE.MeshBasicMaterial({
      map: new THREE.CanvasTexture(canvas), transparent: true, opacity, depthWrite: false,
    })
  );
  mesh.rotation.x = -Math.PI / 2;
  mesh.renderOrder = -1;
  return mesh;
}

/** Tee silhouette, front view, about 1.24 wide and 1.12 tall. */
function teeShape() {
  const s = new THREE.Shape();
  s.moveTo(-0.15, 0.56);
  s.quadraticCurveTo(0, 0.42, 0.15, 0.56);
  s.lineTo(0.36, 0.5);
  s.quadraticCurveTo(0.5, 0.45, 0.62, 0.27);
  s.lineTo(0.49, 0.15);
  s.quadraticCurveTo(0.42, 0.21, 0.35, 0.27);
  s.quadraticCurveTo(0.33, -0.1, 0.36, -0.56);
  s.quadraticCurveTo(0, -0.59, -0.36, -0.56);
  s.quadraticCurveTo(-0.33, -0.1, -0.35, 0.27);
  s.quadraticCurveTo(-0.42, 0.21, -0.49, 0.15);
  s.lineTo(-0.62, 0.27);
  s.quadraticCurveTo(-0.5, 0.45, -0.36, 0.5);
  s.lineTo(-0.15, 0.56);
  return s;
}
const TEE_DEPTH = 0.05;
const TEE_BEVEL = 0.045;
const TEE_FRONT = TEE_DEPTH / 2 + TEE_BEVEL + 0.003;
let teeGeometry = null;
function getTeeGeometry() {
  if (!teeGeometry) {
    teeGeometry = new THREE.ExtrudeGeometry(teeShape(), {
      depth: TEE_DEPTH, bevelEnabled: true, bevelThickness: TEE_BEVEL, bevelSize: 0.03,
      bevelSegments: 5, curveSegments: 20,
    });
    teeGeometry.translate(0, 0, -TEE_DEPTH / 2);
    teeGeometry.computeVertexNormals();
  }
  return teeGeometry;
}
function fabric(hex) {
  return new THREE.MeshPhysicalMaterial({
    color: hex, roughness: 0.92, sheen: 1, sheenRoughness: 0.55,
    sheenColor: new THREE.Color(0xffffff).multiplyScalar(0.35),
  });
}

const chrome = () => new THREE.MeshStandardMaterial({ color: 0xd0d0d0, metalness: 1, roughness: 0.28 });

/** A wire coat hanger; its hook top sits at y = 0.78. */
function hanger() {
  const group = new THREE.Group();
  const material = chrome();
  const shoulders = new THREE.CatmullRomCurve3([
    new THREE.Vector3(-0.44, 0.47, 0), new THREE.Vector3(-0.2, 0.56, 0),
    new THREE.Vector3(0, 0.62, 0), new THREE.Vector3(0.2, 0.56, 0), new THREE.Vector3(0.44, 0.47, 0),
  ]);
  group.add(new THREE.Mesh(new THREE.TubeGeometry(shoulders, 40, 0.012, 8), material));
  const neck = new THREE.Mesh(new THREE.CylinderGeometry(0.012, 0.012, 0.07, 8), material);
  neck.position.y = 0.655;
  group.add(neck);
  const hook = new THREE.Mesh(new THREE.TorusGeometry(0.045, 0.012, 8, 24, Math.PI * 1.3), material);
  hook.position.set(0.0, 0.735, 0);
  hook.rotation.set(0, Math.PI / 2, -Math.PI * 0.15);
  group.add(hook);
  return group;
}

// ===========================================================================
// Scenes. Each builder returns:
//   group   the scene's root, brought in when its card is first seen
//   spin    the object that dragging turns (usually inside group)
//   view    { dir, target, radius } for framing the camera
//   motion  'spin' (keeps turning), 'sway' (rocks gently) or 'still'
//   apply(key, value)            a choice from the chapter
//   update(time, dt)             per frame while its card is on screen
//   pick(raycaster)              optional: a tap on the scene
//   onEnter()                    optional: each time its card scrolls into view
// ===========================================================================

function teesScene(ctx, service) {
  const group = new THREE.Group();
  const spin = new THREE.Group();
  group.add(spin);
  const colours = service.choices.colour || [];
  // Spaced and angled so each tee's chest print shows past its neighbour.
  const spacing = 0.27;
  const hang = Math.PI / 3.6;
  const width = (colours.length - 1) * spacing;
  const railY = 0.83;

  const metal = chrome();
  const rail = new THREE.Mesh(new THREE.CylinderGeometry(0.02, 0.02, width + 0.7, 16), metal);
  rail.rotation.z = Math.PI / 2;
  rail.position.y = railY;
  spin.add(rail);
  [-1, 1].forEach((side) => {
    const post = new THREE.Mesh(new THREE.CylinderGeometry(0.022, 0.022, 1.95, 16), metal);
    post.position.set(side * (width / 2 + 0.35), railY - 0.975, 0);
    spin.add(post);
    const foot = new THREE.Mesh(new THREE.CylinderGeometry(0.018, 0.018, 0.5, 12), metal);
    foot.rotation.x = Math.PI / 2;
    foot.position.set(side * (width / 2 + 0.35), railY - 1.94, 0);
    spin.add(foot);
  });
  const floor = contactShadow(width + 1.4, 1.2, 0.5);
  floor.position.y = railY - 1.95;
  spin.add(floor);

  // Every tee carries the InkPro print on the left chest, the pocket side
  // (the viewer's right): small on the rail, and at the print size picked in
  // the card on the chosen tee. A big print slides in towards the middle so
  // it stays on the body of the tee.
  const POCKET = { x: 0.17, y: 0.24, edge: 0.32 };
  const RAIL_WIDTH = 0.14;
  const printGeometry = new THREE.PlaneGeometry(1, 1);
  const printMaterial = new THREE.MeshStandardMaterial({
    map: ctx.logo, transparent: true, roughness: 0.7, polygonOffset: true, polygonOffsetFactor: -2,
  });
  const printWidths = { a5: 0.2, a4: 0.3, a3: 0.42 };
  let printWidth = printWidths[service.picks.size] || 0.3;
  // Every tee also carries the logo across the upper back, turned to face out
  // the back so it reads the right way round when the rack is dragged about.
  const BACK = { y: 0.2, w: 0.34 };

  const tees = colours.map((colour, i) => {
    const holder = new THREE.Group();
    const home = new THREE.Vector3(-width / 2 + i * spacing, railY - 0.78, 0);
    holder.position.copy(home);
    holder.rotation.y = hang;
    holder.add(hanger());
    const shirt = new THREE.Mesh(getTeeGeometry(), fabric(colour.value));
    shirt.userData.index = i;
    holder.add(shirt);
    const print = new THREE.Mesh(printGeometry, printMaterial);
    print.position.set(POCKET.x, POCKET.y, TEE_FRONT);
    print.scale.setScalar(RAIL_WIDTH);
    holder.add(print);
    const back = new THREE.Mesh(printGeometry, printMaterial);
    back.position.set(0, BACK.y, -TEE_FRONT);
    back.rotation.y = Math.PI;
    back.scale.setScalar(BACK.w);
    holder.add(back);
    spin.add(holder);
    return { holder, shirt, print, back, home, colour, phase: i * 1.7 };
  });

  let selected = Math.max(0, colours.findIndex((c) => c.value === service.picks.colour));
  function select(index) {
    selected = index;
  }
  select(selected);

  return {
    group, spin, motion: 'sway',
    view: { dir: [0.3, 0.12, 1], target: [0, -0.12, 0.3], radius: 1.4 },
    apply(key, value) {
      if (key === 'colour') {
        const index = colours.findIndex((c) => c.value === value);
        if (index >= 0) select(index);
      }
      if (key === 'size') printWidth = printWidths[value] || printWidth;
    },
    pick(raycaster) {
      const hit = raycaster.intersectObjects(tees.map((t) => t.shirt), false)[0];
      if (!hit) return null;
      const index = hit.object.userData.index;
      select(index);
      return { key: 'colour', value: colours[index].value, label: colours[index].label };
    },
    update(time, dt) {
      const aspect = ctx.logo.image ? ctx.logo.image.height / ctx.logo.image.width : 0.58;
      tees.forEach((tee, i) => {
        const chosen = i === selected;
        const w = damp(tee.print.scale.x, chosen ? printWidth : RAIL_WIDTH, 8, dt);
        tee.print.scale.set(w, w * aspect, 1);
        tee.back.scale.set(BACK.w, BACK.w * aspect, 1);
        // Kept clear of the edge as it grows, so it never hangs off the tee.
        const pocketX = Math.min(POCKET.x, POCKET.edge - w / 2);
        tee.print.position.x = damp(tee.print.position.x, pocketX, 8, dt);
        // The chosen tee comes off the rail towards the viewer and turns to face them.
        const target = chosen ? new THREE.Vector3(0, -0.06, 0.78) : tee.home;
        tee.holder.position.x = damp(tee.holder.position.x, target.x, 5, dt);
        tee.holder.position.y = damp(tee.holder.position.y, target.y, 5, dt);
        tee.holder.position.z = damp(tee.holder.position.z, target.z, 5, dt);
        tee.holder.rotation.y = damp(tee.holder.rotation.y, chosen ? 0 : hang, 5, dt);
        const sway = ctx.reduced ? 0 : Math.sin(time * 1.3 + tee.phase) * (chosen ? 0.02 : 0.045);
        tee.holder.rotation.z = sway;
      });
    },
  };
}

function jerseyScene(ctx, service) {
  const group = new THREE.Group();
  const spin = new THREE.Group();
  group.add(spin);
  const holder = new THREE.Group();
  holder.position.y = -0.2;
  holder.add(hanger());
  const shirt = new THREE.Mesh(getTeeGeometry(), fabric(service.picks.colour));
  holder.add(shirt);
  spin.add(holder);
  const picks = { ...service.picks };

  const texture = canvasTexture(1024, 1024, (g, w, h) => {
    const ink = inkOn(picks.colour);
    const name = (picks.name || '').toUpperCase();
    const number = (picks.number || '').replace(/[^0-9]/g, '');
    g.fillStyle = ink;
    g.textAlign = 'center';
    g.textBaseline = 'alphabetic';
    if (name) {
      // Arched across the shoulders, as it is pressed on a real kit.
      const size = fitFont(g, name, w * 0.78, 120);
      g.font = `${size}px ${DISPLAY_FONT}`;
      const total = g.measureText(name).width + (name.length - 1) * 6;
      const radius = 1500;
      let angle = -total / 2 / radius;
      for (const letter of name) {
        const lw = g.measureText(letter).width;
        g.save();
        g.translate(w / 2, 210 + radius);
        g.rotate(angle + lw / 2 / radius);
        g.fillText(letter, 0, -radius);
        g.restore();
        angle += (lw + 6) / radius;
      }
    }
    if (number) {
      g.font = `420px ${DISPLAY_FONT}`;
      g.lineWidth = 18;
      g.strokeStyle = ink === '#ffffff' ? 'rgba(0,0,0,0.25)' : 'rgba(255,255,255,0.35)';
      g.strokeText(number, w / 2, 690);
      g.fillText(number, w / 2, 690);
    }
  }, ctx.renderer);
  const print = new THREE.Mesh(
    new THREE.PlaneGeometry(0.66, 0.66),
    new THREE.MeshStandardMaterial({ map: texture, transparent: true, roughness: 0.55, polygonOffset: true, polygonOffsetFactor: -2 })
  );
  print.position.set(0, 0.02, TEE_FRONT);
  holder.add(print);
  texture.redraw();

  const floor = contactShadow(1.4, 0.8, 0.35);
  floor.position.y = -0.95;
  group.add(floor);

  return {
    group, spin, motion: 'sway',
    view: { dir: [0.15, 0.05, 1], target: [0, -0.08, 0], radius: 0.9 },
    apply(key, value) {
      picks[key] = value;
      if (key === 'colour') shirt.material.color.set(value);
      texture.redraw();
    },
    update() {},
  };
}

/** A print: brand colour, the logo and a line of copy, for flat media. */
function drawBrandPrint(g, w, h, colour, logo, headline, options = {}) {
  const ink = inkOn(colour);
  g.fillStyle = colour;
  g.fillRect(0, 0, w, h);
  // A CMYK ribbon through the print, so even a black banner has some colour.
  const band = h * (options.bandHeight || 0.07);
  ['#00aeef', '#ec008c', '#ffd200'].forEach((c, i) => {
    g.fillStyle = c;
    g.fillRect(0, h * (options.bandAt || 0.82) + i * band * 0.34, w, band * 0.34);
  });
  if (options.vertical) {
    drawContained(g, logo, w * 0.1, h * 0.05, w * 0.8, h * 0.2);
    g.fillStyle = ink;
    g.textAlign = 'center';
    g.textBaseline = 'middle';
    headline.forEach((line, i) => {
      const size = fitFont(g, line, w * 0.84, 170);
      g.font = `${size}px ${DISPLAY_FONT}`;
      g.fillText(line, w / 2, h * (0.38 + i * 0.12));
    });
  } else {
    drawContained(g, logo, w * 0.05, h * 0.12, w * 0.32, h * 0.62);
    g.fillStyle = ink;
    g.textAlign = 'left';
    g.textBaseline = 'middle';
    headline.forEach((line, i) => {
      const size = fitFont(g, line, w * 0.55, h * 0.2);
      g.font = `${size}px ${DISPLAY_FONT}`;
      g.fillText(line, w * 0.4, h * (0.34 + i * 0.24));
    });
  }
}

function bannerScene(ctx, service) {
  const group = new THREE.Group();
  const spin = new THREE.Group();
  group.add(spin);
  let colour = service.picks.colour;
  const texture = canvasTexture(2048, 880, (g, w, h) => {
    drawBrandPrint(g, w, h, colour, ctx.logo.image, ['YOUR BANNER', 'PRINTED PROPERLY']);
    // Hem line and eyelets, printed where the real ones sit.
    g.strokeStyle = 'rgba(0,0,0,0.25)';
    g.lineWidth = 6;
    g.strokeRect(18, 18, w - 36, h - 36);
  }, ctx.renderer);
  texture.redraw();

  const W = 2.2;
  const H = 0.94;
  const geometry = new THREE.PlaneGeometry(W, H, 60, 24);
  const base = geometry.attributes.position.array.slice();
  const banner = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({
    map: texture, side: THREE.DoubleSide, roughness: 0.62,
  }));
  spin.add(banner);

  const metal = chrome();
  const eyelets = [];
  [-1, 1].forEach((sx) => [-1, 1].forEach((sy) => {
    const eyelet = new THREE.Mesh(new THREE.TorusGeometry(0.018, 0.007, 8, 16), metal);
    eyelet.position.set(sx * (W / 2 - 0.035), sy * (H / 2 - 0.035), 0.004);
    spin.add(eyelet);
    eyelets.push(eyelet);
  }));
  [-1, 1].forEach((side) => {
    const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.022, 0.022, 2.0, 16), metal);
    pole.position.set(side * (W / 2 + 0.14), -0.42, 0);
    spin.add(pole);
    const foot = new THREE.Mesh(new THREE.CylinderGeometry(0.16, 0.18, 0.04, 32), new THREE.MeshStandardMaterial({ color: 0x1b1b1d, roughness: 0.5, metalness: 0.4 }));
    foot.position.set(side * (W / 2 + 0.14), -1.4, 0);
    spin.add(foot);
    [-1, 1].forEach((sy) => {
      const tie = new THREE.Mesh(new THREE.CylinderGeometry(0.004, 0.004, 0.14, 6), new THREE.MeshStandardMaterial({ color: 0x111111 }));
      tie.rotation.z = Math.PI / 2;
      tie.position.set(side * (W / 2 + 0.07), sy * (H / 2 - 0.035), 0);
      spin.add(tie);
    });
  });
  const floor = contactShadow(3.2, 1.0, 0.45);
  floor.position.y = -1.42;
  spin.add(floor);

  const position = geometry.attributes.position;
  return {
    group, spin, motion: 'sway',
    view: { dir: [0.28, 0.06, 1], target: [0, -0.2, 0], radius: 1.45 },
    apply(key, value) {
      if (key === 'colour') { colour = value; texture.redraw(); }
    },
    update(time) {
      if (ctx.reduced) return;
      // A breeze: zero at both tied edges, strongest across the middle.
      for (let i = 0; i < position.count; i++) {
        const x = base[i * 3];
        const y = base[i * 3 + 1];
        const pin = Math.sin(((x + W / 2) / W) * Math.PI);
        position.array[i * 3 + 2] = pin * (0.055 * Math.sin(x * 2.6 - time * 2.1) + 0.022 * Math.sin(y * 5 + x * 3 - time * 3.3));
      }
      position.needsUpdate = true;
      geometry.computeVertexNormals();
    },
  };
}

function stickerScene(ctx, service) {
  const group = new THREE.Group();
  const spin = new THREE.Group();
  group.add(spin);
  const picks = { ...service.picks };
  const W = 1.3;
  const H = 0.9;
  const radius = 0.08;

  const wall = new THREE.Mesh(
    new RoundedBoxGeometry(2.3, 1.65, 0.08, 4, 0.02),
    new THREE.MeshStandardMaterial({ color: 0x1d1d20, roughness: 0.92 })
  );
  wall.position.z = -0.045;
  spin.add(wall);

  function roundedRect(g, x, y, w, h, r) {
    g.beginPath();
    g.moveTo(x + r, y);
    g.arcTo(x + w, y, x + w, y + h, r);
    g.arcTo(x + w, y + h, x, y + h, r);
    g.arcTo(x, y + h, x, y, r);
    g.arcTo(x, y, x + w, y, r);
    g.closePath();
  }
  const R = 1024 * (radius / W);
  const mask = canvasTexture(1024, 709, (g, w, h) => {
    g.fillStyle = '#000';
    g.fillRect(0, 0, w, h);
    g.fillStyle = '#fff';
    roundedRect(g, 0, 0, w, h, R);
    g.fill();
  }, ctx.renderer);
  mask.colorSpace = THREE.NoColorSpace;
  mask.redraw();
  const art = canvasTexture(1024, 709, (g, w, h) => {
    g.fillStyle = '#f4f4f0';
    g.fillRect(0, 0, w, h);
    const inset = 22;
    g.save();
    roundedRect(g, inset, inset, w - inset * 2, h - inset * 2, R - inset / 2);
    g.clip();
    drawBrandPrint(g, w, h, picks.colour, ctx.logo.image, ['STICK IT', 'ANYWHERE'], { bandAt: 0.8 });
    g.restore();
  }, ctx.renderer);
  art.redraw();

  const geometry = new THREE.PlaneGeometry(W, H, 48, 34);
  const base = geometry.attributes.position.array.slice();
  const front = new THREE.MeshPhysicalMaterial({ map: art, alphaMap: mask, alphaTest: 0.5, roughness: 0.15, clearcoat: 1, clearcoatRoughness: 0.05 });
  const back = new THREE.MeshStandardMaterial({ color: 0xe9e9e4, alphaMap: mask, alphaTest: 0.5, side: THREE.BackSide, roughness: 0.8 });
  const sticker = new THREE.Mesh(geometry, front);
  const backing = new THREE.Mesh(geometry, back);
  sticker.position.z = backing.position.z = 0.003;
  spin.add(sticker, backing);

  function finish(value) {
    const gloss = value !== 'matte';
    front.roughness = gloss ? 0.15 : 0.75;
    front.clearcoat = gloss ? 1 : 0;
  }
  finish(picks.finish);

  // The peel: the bottom-right corner rolls back off the wall around a fold
  // line that sweeps in and out.
  const corner = new THREE.Vector2(W / 2, -H / 2);
  const n = new THREE.Vector2(1, -1).normalize();
  const roll = 0.07;
  const position = geometry.attributes.position;
  function peel(amount) {
    for (let i = 0; i < position.count; i++) {
      const x = base[i * 3];
      const y = base[i * 3 + 1];
      const s = (corner.x - x) * n.x + (corner.y - y) * n.y; // distance in from the corner
      const past = amount - s;
      if (past > 0) {
        const a = Math.min(past / roll, Math.PI * 0.95);
        const along = roll * Math.sin(a) - past;
        position.array[i * 3] = x + n.x * along;
        position.array[i * 3 + 1] = y + n.y * along;
        position.array[i * 3 + 2] = roll * (1 - Math.cos(a)) + (past > roll * Math.PI ? (past - roll * Math.PI) * 0.15 : 0);
      } else {
        position.array[i * 3] = x;
        position.array[i * 3 + 1] = y;
        position.array[i * 3 + 2] = 0;
      }
    }
    position.needsUpdate = true;
    geometry.computeVertexNormals();
  }
  peel(0.22);

  return {
    group, spin, motion: 'sway',
    view: { dir: [0.42, 0.12, 1], target: [0, 0, 0], radius: 1.05 },
    apply(key, value) {
      picks[key] = value;
      if (key === 'finish') finish(value);
      else art.redraw();
    },
    update(time) {
      if (!ctx.reduced) peel(0.2 + 0.1 * Math.sin(time * 0.9));
    },
  };
}

function bottleScene(ctx, service) {
  const group = new THREE.Group();
  const spin = new THREE.Group();
  group.add(spin);
  const picks = { ...service.picks };
  // Plain transparency rather than transmission: refraction costs a whole
  // extra render pass per frame, which shows up as scroll jank.
  const glass = new THREE.MeshPhysicalMaterial({
    color: 0xcfe3ea, roughness: 0.05, transparent: true, opacity: 0.32, clearcoat: 1, depthWrite: false,
  });

  const label = canvasTexture(2048, 560, (g, w, h) => {
    const ink = inkOn(picks.colour);
    g.fillStyle = picks.colour;
    g.fillRect(0, 0, w, h);
    // Printed twice around the wrap so a face is always towards the viewer.
    [0, w / 2].forEach((x0) => {
      drawContained(g, ctx.logo.image, x0 + w * 0.06, h * 0.12, w * 0.38, h * 0.48);
      g.fillStyle = ink;
      g.textAlign = 'center';
      g.font = `${h * 0.13}px ${DISPLAY_FONT}`;
      g.fillText(picks.container === 'jar' ? 'SMALL BATCH HONEY' : 'SMALL BATCH', x0 + w / 4, h * 0.75);
      g.font = `600 ${h * 0.07}px Inter, sans-serif`;
      g.fillText('YOUR LABEL HERE', x0 + w / 4, h * 0.88);
    });
  }, ctx.renderer);

  let current = null;
  function build() {
    if (current) spin.remove(current);
    const jar = picks.container === 'jar';
    const vessel = new THREE.Group();
    const profile = (jar
      ? [[0, -0.45], [0.34, -0.45], [0.38, -0.41], [0.38, 0.3], [0.34, 0.36], [0.33, 0.42], [0, 0.42]]
      : [[0, -0.62], [0.25, -0.62], [0.28, -0.57], [0.28, 0.14], [0.24, 0.28], [0.12, 0.42], [0.1, 0.5], [0.1, 0.6], [0, 0.6]]
    ).map(([r, y]) => new THREE.Vector2(r, y));
    vessel.add(new THREE.Mesh(new THREE.LatheGeometry(profile, 72), glass));
    const fill = jar ? 0.25 : 0.1;
    const contents = new THREE.Mesh(
      new THREE.CylinderGeometry(jar ? 0.355 : 0.255, jar ? 0.355 : 0.255, (jar ? 0.43 : 0.6) + fill, 64),
      new THREE.MeshPhysicalMaterial({ color: jar ? 0xd98e04 : 0x8a3b12, roughness: 0.15, clearcoat: 1, transparent: true, opacity: 0.92 })
    );
    contents.position.y = (jar ? -0.43 : -0.6) + ((jar ? 0.43 : 0.6) + fill) / 2 + 0.01;
    vessel.add(contents);
    const labelHeight = jar ? 0.38 : 0.44;
    const wrap = new THREE.Mesh(
      new THREE.CylinderGeometry(jar ? 0.384 : 0.284, jar ? 0.384 : 0.284, labelHeight, 72, 1, true),
      new THREE.MeshStandardMaterial({ map: label, roughness: 0.45 })
    );
    wrap.position.y = jar ? -0.06 : -0.25;
    vessel.add(wrap);
    const capMaterial = new THREE.MeshStandardMaterial({ color: jar ? 0x111111 : 0x1a1a1a, metalness: 0.6, roughness: 0.35 });
    const cap = new THREE.Mesh(new THREE.CylinderGeometry(jar ? 0.36 : 0.11, jar ? 0.36 : 0.11, jar ? 0.13 : 0.13, 48), capMaterial);
    cap.position.y = jar ? 0.48 : 0.64;
    vessel.add(cap);
    const floor = contactShadow(1.2, 1.2, 0.6);
    floor.position.y = jar ? -0.452 : -0.622;
    vessel.add(floor);
    vessel.position.y = jar ? -0.05 : -0.02;
    current = vessel;
    spin.add(vessel);
    label.redraw();
  }
  build();

  return {
    group, spin, motion: 'spin',
    view: { dir: [0.15, 0.22, 1], target: [0, -0.02, 0], radius: 0.78 },
    apply(key, value) {
      picks[key] = value;
      if (key === 'container') build();
      else label.redraw();
    },
    update() {},
  };
}

/** The car's file, fetched and parsed once for the page: the hero and the
 * card each take a copy (geometry and textures shared), so the model is
 * decoded once, not twice. It is meshopt-compressed with WebP textures (see
 * static/models/README.md), hence the decoder. showcase.js starts the
 * download as the page opens (window.inkCarFile); if that failed or never
 * ran, the loader fetches it itself. */
let carFile = null;
const carProgress = new Set();
function loadCar(url, progress) {
  if (progress) carProgress.add(progress);
  if (!carFile) {
    const loader = new GLTFLoader().setMeshoptDecoder(MeshoptDecoder);
    const fetchItself = () => new Promise((resolve, reject) => {
      loader.load(url, resolve, (event) => {
        if (event.total) carProgress.forEach((report) => report(event.loaded / event.total));
      }, reject);
    });
    const early = window.inkCarFile;
    carFile = early
      ? early.then(
        (bytes) => new Promise((resolve, reject) => {
          loader.parse(bytes, url.slice(0, url.lastIndexOf('/') + 1), resolve, reject);
        }),
        fetchItself,
      )
      : fetchItself();
  }
  return carFile;
}

function carScene(ctx, service) {
  const group = new THREE.Group();
  const spin = new THREE.Group();
  group.add(spin);
  const picks = { ...service.picks };
  const paints = [];
  const decals = [];
  const decalMaterial = new THREE.MeshPhysicalMaterial({
    map: ctx.logo, transparent: true, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -4,
    roughness: 0.35, clearcoat: 1,
  });

  const FINISHES = {
    gloss: { roughness: 0.22, clearcoat: 1, clearcoatRoughness: 0.03 },
    satin: { roughness: 0.42, clearcoat: 0.35, clearcoatRoughness: 0.35 },
    matte: { roughness: 0.78, clearcoat: 0, clearcoatRoughness: 1 },
  };
  function paint() {
    const finish = FINISHES[picks.finish] || FINISHES.gloss;
    paints.forEach((m) => {
      m.color.set(picks.colour);
      Object.assign(m, finish);
      // The flake normal map reads as orange peel on a matte wrap.
      m.normalScale && m.normalScale.setScalar(picks.finish === 'matte' ? 0 : 0.25);
    });
    decals.forEach((d) => { d.visible = picks.logo !== 'off'; });
  }

  const ready = new Promise((resolve, reject) => {
    loadCar(ctx.config.car, ctx.progress).then((gltf) => {
      const car = gltf.scene.clone(true);
      const box = new THREE.Box3().setFromObject(car);
      const size = box.getSize(new THREE.Vector3());
      const scale = 3.2 / Math.max(size.x, size.z);
      car.scale.setScalar(scale);
      box.setFromObject(car);
      const centre = box.getCenter(new THREE.Vector3());
      car.position.sub(new THREE.Vector3(centre.x, box.min.y, centre.z));
      const holder = new THREE.Group();
      holder.add(car);
      holder.position.y = -0.55;
      spin.add(holder);

      const seen = new Set();
      car.traverse((object) => {
        if (!object.isMesh) return;
        const material = object.material;
        // The glass refracts (transmission), which re-renders the scene every
        // frame; tinted transparency looks the same at this size.
        if (material && material.transmission > 0) {
          material.transmission = 0;
          material.transparent = true;
          material.opacity = 0.35;
          material.depthWrite = false;
        }
        if (material && /^Paint 1/.test(material.name || '') && !seen.has(material)) {
          seen.add(material);
          paints.push(material);
        }
      });

      const shadowBox = new THREE.Box3().setFromObject(holder);
      const footprint = shadowBox.getSize(new THREE.Vector3());
      const floor = contactShadow(footprint.x * 1.25, footprint.z * 1.35, 0.75);
      floor.position.y = -0.548;
      spin.add(floor);

      addDoorLogos(car, holder);
      paint();
      resolve();
    }, reject);
  });

  /** Projects the logo onto each front door, found by raycasting at it
   * from the side, so it follows the panel's curve. */
  function addDoorLogos(car, holder) {
    spin.updateMatrixWorld(true);
    const carBox = new THREE.Box3().setFromObject(car);
    const carSize = carBox.getSize(new THREE.Vector3());
    const across = carSize.x < carSize.z ? 'x' : 'z'; // the car's width axis
    const inverse = spin.matrixWorld.clone().invert();
    ['BodyDoorLColor1', 'BodyDoorRColor1'].forEach((name) => {
      const door = car.getObjectByName(name);
      if (!door) return;
      const meshes = [];
      door.traverse((o) => { if (o.isMesh) meshes.push(o); });
      if (!meshes.length) return;
      const doorBox = new THREE.Box3().setFromObject(door);
      const centre = doorBox.getCenter(new THREE.Vector3());
      const outward = new THREE.Vector3();
      outward[across] = Math.sign(centre[across] - carBox.getCenter(new THREE.Vector3())[across]) || 1;
      const origin = centre.clone().addScaledVector(outward, 5);
      const hit = new THREE.Raycaster(origin, outward.clone().negate()).intersectObjects(meshes, false)[0];
      if (!hit) return;
      const normal = hit.face.normal.clone().transformDirection(hit.object.matrixWorld);
      const helper = new THREE.Object3D();
      helper.position.copy(hit.point);
      helper.lookAt(hit.point.clone().add(normal));
      const doorLength = doorBox.getSize(new THREE.Vector3())[across === 'x' ? 'z' : 'x'];
      const aspect = ctx.logo.image ? ctx.logo.image.height / ctx.logo.image.width : 0.58;
      const w = doorLength * 0.62;
      const geometry = new DecalGeometry(hit.object, hit.point, helper.rotation, new THREE.Vector3(w, w * aspect, 0.5));
      geometry.applyMatrix4(inverse); // world space -> the spin group's space
      const decal = new THREE.Mesh(geometry, decalMaterial);
      spin.add(decal);
      decals.push(decal);
    });
  }

  return {
    group, spin, motion: 'spin', ready,
    view: { dir: [1, 0.42, 1.15], target: [0, -0.15, 0], radius: 1.75 },
    apply(key, value) {
      picks[key] = value;
      paint();
    },
    update() {},
  };
}

function windowScene(ctx, service) {
  const group = new THREE.Group();
  const spin = new THREE.Group();
  group.add(spin);
  const W = 1.7;
  const H = 1.15;
  const perforation = canvasTexture(1700, 1150, (g, w, h) => {
    const gradient = g.createLinearGradient(0, 0, w, h);
    gradient.addColorStop(0, '#00aeef');
    gradient.addColorStop(0.55, '#ec008c');
    gradient.addColorStop(1, '#ffd200');
    g.fillStyle = gradient;
    g.fillRect(0, 0, w, h);
    drawContained(g, ctx.logo.image, w * 0.08, h * 0.1, w * 0.4, h * 0.45);
    g.fillStyle = '#fff';
    g.textBaseline = 'middle';
    g.font = `${fitFont(g, 'YOUR SHOPFRONT', w * 0.8, 150)}px ${DISPLAY_FONT}`;
    g.fillText('YOUR SHOPFRONT', w * 0.08, h * 0.68);
    g.font = `${fitFont(g, 'GRAPHIC HERE', w * 0.8, 150)}px ${DISPLAY_FONT}`;
    g.fillText('GRAPHIC HERE', w * 0.08, h * 0.84);
    // The perforations, printed over the art the way the film is cut.
    g.fillStyle = 'rgba(0,0,0,0.28)';
    for (let y = 6; y < h; y += 14) for (let x = 6 + ((y / 14) % 2) * 7; x < w; x += 14) {
      g.beginPath(); g.arc(x, y, 3.2, 0, TAU); g.fill();
    }
  }, ctx.renderer);
  perforation.redraw();

  const outside = new THREE.Mesh(new THREE.PlaneGeometry(W, H), new THREE.MeshStandardMaterial({ map: perforation, roughness: 0.35 }));
  outside.position.z = 0.002;
  const insideDots = canvasTexture(64, 64, (g) => {
    g.fillStyle = 'rgba(0,0,0,0.9)';
    g.fillRect(0, 0, 64, 64);
    g.globalCompositeOperation = 'destination-out';
    g.beginPath(); g.arc(32, 32, 20, 0, TAU); g.fill();
  }, ctx.renderer);
  insideDots.redraw();
  insideDots.wrapS = insideDots.wrapT = THREE.RepeatWrapping;
  insideDots.repeat.set(70, 47);
  const inside = new THREE.Mesh(new THREE.PlaneGeometry(W, H), new THREE.MeshBasicMaterial({ map: insideDots, transparent: true, side: THREE.BackSide, depthWrite: false }));
  inside.position.z = -0.002;
  const glass = new THREE.Mesh(new THREE.PlaneGeometry(W, H), new THREE.MeshPhysicalMaterial({ color: 0x9fb8c0, roughness: 0.02, transparent: true, opacity: 0.12, side: THREE.DoubleSide, depthWrite: false }));
  spin.add(glass, outside, inside);

  const frame = new THREE.MeshStandardMaterial({ color: 0x2a2b2e, metalness: 0.85, roughness: 0.35 });
  const t = 0.07;
  [[0, H / 2 + t / 2, W + t * 2, t], [0, -H / 2 - t / 2, W + t * 2, t], [-W / 2 - t / 2, 0, t, H], [W / 2 + t / 2, 0, t, H]].forEach(([x, y, w, h]) => {
    const bar = new THREE.Mesh(new RoundedBoxGeometry(w, h, 0.09, 2, 0.01), frame);
    bar.position.set(x, y, 0);
    spin.add(bar);
  });

  // The street, seen through the film from inside the shop.
  const street = canvasTexture(1024, 640, (g, w, h) => {
    const sky = g.createLinearGradient(0, 0, 0, h);
    sky.addColorStop(0, '#5fb6e8');
    sky.addColorStop(0.65, '#c9e7f5');
    sky.addColorStop(0.66, '#7d8790');
    sky.addColorStop(1, '#4a5157');
    g.fillStyle = sky;
    g.fillRect(0, 0, w, h);
    g.fillStyle = '#fff6c4';
    g.beginPath(); g.arc(w * 0.78, h * 0.2, 46, 0, TAU); g.fill();
    const buildings = [[0.02, 0.32, 0.16], [0.2, 0.22, 0.12], [0.35, 0.4, 0.18], [0.56, 0.28, 0.14], [0.73, 0.36, 0.2]];
    buildings.forEach(([x, top, bw], i) => {
      g.fillStyle = ['#2f4858', '#33658a', '#86bbd8', '#f6ae2d', '#f26419'][i];
      g.fillRect(x * w, top * h, bw * w, (0.66 - top) * h);
    });
    g.fillStyle = 'rgba(255,255,255,0.5)';
    for (let x = 0; x < w; x += 90) g.fillRect(x, h * 0.84, 50, 8);
  }, ctx.renderer);
  street.redraw();
  const backdrop = new THREE.Mesh(new THREE.PlaneGeometry(4, 2.5), new THREE.MeshBasicMaterial({ map: street, transparent: true, opacity: 0 }));
  backdrop.position.z = 1.6;
  backdrop.rotation.y = Math.PI;
  spin.add(backdrop);

  const floor = contactShadow(2.4, 0.6, 0.4);
  floor.position.y = -H / 2 - t - 0.01;
  spin.add(floor);

  let view = service.picks.view;
  return {
    group, spin, motion: 'sway',
    get baseYaw() { return view === 'inside' ? Math.PI : 0; },
    view: { dir: [0.18, 0.05, 1], target: [0, 0, 0], radius: 1.05 },
    apply(key, value) { if (key === 'view') view = value; },
    update(time, dt) {
      backdrop.material.opacity = damp(backdrop.material.opacity, view === 'inside' ? 1 : 0, 4, dt);
      backdrop.visible = backdrop.material.opacity > 0.01;
    },
  };
}

function canvasPrintScene(ctx, service) {
  const group = new THREE.Group();
  const spin = new THREE.Group();
  group.add(spin);
  const SIZES = { a3: [0.35, 0.42], a2: [0.61, 0.42], a1: [0.64, 0.9], a0: [0.8, 1.2] };
  const SCALE = 1.55;
  let size = SIZES[service.picks.size] || SIZES.a2;

  // A soft shadow behind, as if hung a finger's width off a wall.
  const halo = contactShadow(1, 1, 0.6);
  halo.rotation.x = 0;
  halo.position.z = -0.08;
  spin.add(halo);

  // Fallback art while (or instead of) the service photo.
  const art = canvasTexture(1024, 1024, (g, w, h) => {
    const bg = g.createLinearGradient(0, 0, w, h);
    bg.addColorStop(0, '#f4f1ea');
    bg.addColorStop(1, '#dcd6ca');
    g.fillStyle = bg;
    g.fillRect(0, 0, w, h);
    [['0,174,239', 0.3, 0.35, 0.36], ['236,0,140', 0.7, 0.42, 0.34], ['255,210,0', 0.45, 0.74, 0.3]].forEach(([c, x, y, r]) => {
      const blob = g.createRadialGradient(x * w, y * h, 0, x * w, y * h, r * w);
      blob.addColorStop(0, `rgba(${c},0.95)`);
      blob.addColorStop(1, `rgba(${c},0)`);
      g.fillStyle = blob;
      g.fillRect(0, 0, w, h);
    });
    drawContained(g, ctx.logo.image, w * 0.2, h * 0.36, w * 0.6, h * 0.28);
  }, ctx.renderer);
  art.redraw();
  let texture = art;
  let imageAspect = 1;
  if (service.image) {
    new THREE.TextureLoader().setCrossOrigin('anonymous').load(service.image, (photo) => {
      photo.colorSpace = THREE.SRGBColorSpace;
      photo.anisotropy = 8;
      imageAspect = photo.image.width / photo.image.height;
      texture = photo;
      front.map = photo;
      front.needsUpdate = true;
      cover();
    }, undefined, () => {}); // a cross-origin refusal keeps the drawn art
  }

  const front = new THREE.MeshStandardMaterial({ map: art, roughness: 0.75 });
  const edge = new THREE.MeshStandardMaterial({ color: 0xd8d4cc, roughness: 0.9 });
  const back = new THREE.MeshStandardMaterial({ color: 0xc8a97e, roughness: 0.9 });
  const print = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 0.045), [edge, edge, edge, edge, front, back]);
  spin.add(print);

  function cover() {
    // Crop the image to the canvas's proportions rather than stretch it.
    const aspect = print.scale.x / print.scale.y;
    texture.wrapS = texture.wrapT = THREE.ClampToEdgeWrapping;
    if (imageAspect > aspect) {
      texture.repeat.set(aspect / imageAspect, 1);
      texture.offset.set((1 - texture.repeat.x) / 2, 0);
    } else {
      texture.repeat.set(1, imageAspect / aspect);
      texture.offset.set(0, (1 - texture.repeat.y) / 2);
    }
  }
  print.scale.set(size[0] * SCALE, size[1] * SCALE, 1);
  cover();

  return {
    group, spin, motion: 'sway',
    view: { dir: [0.2, 0.04, 1], target: [0, 0, 0], radius: 1.0 },
    apply(key, value) { if (key === 'size') size = SIZES[value] || size; },
    update(time, dt) {
      const x = damp(print.scale.x, size[0] * SCALE, 6, dt);
      const y = damp(print.scale.y, size[1] * SCALE, 6, dt);
      if (Math.abs(x - print.scale.x) > 1e-4 || Math.abs(y - print.scale.y) > 1e-4) {
        print.scale.set(x, y, 1);
        cover();
      }
      halo.scale.set(x * 1.5, y * 1.4, 1);
    },
  };
}

function pullupScene(ctx, service) {
  const group = new THREE.Group();
  const spin = new THREE.Group();
  group.add(spin);
  let colour = service.picks.colour;
  const W = 0.85;
  const H = 2.0;
  const baseY = -1.0;
  const texture = canvasTexture(680, 1600, (g, w, h) => {
    drawBrandPrint(g, w, h, colour, ctx.logo.image, ['YOUR', 'BRAND', 'STANDS', 'OUT'], { vertical: true, bandAt: 0.86, bandHeight: 0.05 });
  }, ctx.renderer);
  texture.redraw();

  const metal = chrome();
  const base = new THREE.Mesh(new RoundedBoxGeometry(W + 0.08, 0.1, 0.22, 4, 0.04), metal);
  base.position.y = baseY + 0.05;
  spin.add(base);
  [-1, 1].forEach((side) => {
    const foot = new THREE.Mesh(new RoundedBoxGeometry(0.06, 0.03, 0.42, 2, 0.012), metal);
    foot.position.set(side * (W / 2 - 0.06), baseY + 0.015, 0);
    spin.add(foot);
  });
  const pole = new THREE.Mesh(new THREE.CylinderGeometry(0.012, 0.012, H, 10), metal);
  pole.position.set(0, baseY + 0.1 + H / 2, -0.05);
  spin.add(pole);

  const geometry = new THREE.PlaneGeometry(W, H);
  geometry.translate(0, H / 2, 0);
  const banner = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial({ map: texture, roughness: 0.55, side: THREE.DoubleSide }));
  banner.position.y = baseY + 0.1;
  spin.add(banner);
  const rail = new THREE.Mesh(new THREE.CylinderGeometry(0.018, 0.018, W + 0.02, 16), metal);
  rail.rotation.z = Math.PI / 2;
  spin.add(rail);
  const floor = contactShadow(1.6, 0.8, 0.5);
  floor.position.y = baseY + 0.001;
  spin.add(floor);

  let unroll = 1;
  return {
    group, spin, motion: 'sway',
    view: { dir: [0.3, 0.06, 1], target: [0, 0, 0], radius: 1.15 },
    onEnter() { if (!ctx.reduced) unroll = 0; },
    apply(key, value) { if (key === 'colour') { colour = value; texture.redraw(); } },
    update(time, dt) {
      unroll = Math.min(1, unroll + dt / 1.4);
      const p = easeOut(unroll);
      // The print pulls up out of the base; the texture stays put on it.
      banner.scale.y = Math.max(0.001, p);
      texture.repeat.y = Math.max(0.001, p);
      texture.offset.y = 1 - texture.repeat.y;
      rail.position.set(0, baseY + 0.1 + H * p, 0.002);
    },
  };
}

function badgeScene(ctx, service) {
  const group = new THREE.Group();
  const spin = new THREE.Group();
  group.add(spin);
  const picks = { ...service.picks };

  const face = canvasTexture(1024, 1024, (g, w) => {
    const c = w / 2;
    g.fillStyle = picks.colour;
    g.beginPath(); g.arc(c, c, c, 0, TAU); g.fill();
    const ink = inkOn(picks.colour);
    // Photo well: a soft portrait placeholder.
    const well = g.createRadialGradient(c, c - 40, 20, c, c, 300);
    well.addColorStop(0, '#e9e6e1');
    well.addColorStop(1, '#a9a49c');
    g.fillStyle = well;
    g.beginPath(); g.arc(c, c, 300, 0, TAU); g.fill();
    g.save();
    g.beginPath(); g.arc(c, c, 300, 0, TAU); g.clip();
    g.fillStyle = 'rgba(70,64,58,0.55)';
    g.beginPath(); g.arc(c, c - 60, 105, 0, TAU); g.fill();
    g.beginPath(); g.ellipse(c, c + 250, 220, 190, 0, Math.PI, 0); g.fill();
    g.restore();
    g.strokeStyle = picks.colour === '#c9a227' ? '#fff' : '#c9a227';
    g.lineWidth = 10;
    g.beginPath(); g.arc(c, c, 305, 0, TAU); g.stroke();
    // Words around the ring.
    function arc(text, radius, centreAngle, inside) {
      g.font = `60px ${DISPLAY_FONT}`;
      g.fillStyle = ink;
      g.textAlign = 'center';
      g.textBaseline = 'middle';
      const spacing = 0.098;
      let angle = centreAngle - ((text.length - 1) * spacing) / 2 * (inside ? -1 : 1);
      for (const letter of text) {
        g.save();
        g.translate(c + Math.cos(angle) * radius, c + Math.sin(angle) * radius);
        g.rotate(angle + (inside ? -Math.PI / 2 : Math.PI / 2));
        g.fillText(letter, 0, 0);
        g.restore();
        angle += inside ? -spacing : spacing;
      }
    }
    arc('IN LOVING MEMORY', 400, -Math.PI / 2, false);
    arc('FOREVER LOVED', 400, Math.PI / 2, true);
  }, ctx.renderer);
  face.redraw();

  const badge = new THREE.Group();
  const metal = chrome();
  const disc = new THREE.Mesh(
    new THREE.CylinderGeometry(0.5, 0.5, 0.05, 96),
    [metal, new THREE.MeshPhysicalMaterial({ map: face, roughness: 0.3, clearcoat: 1 }), new THREE.MeshStandardMaterial({ color: 0xdedede, metalness: 0.9, roughness: 0.35 })]
  );
  disc.rotation.x = Math.PI / 2;
  // The cap's UVs put the image's top a quarter-turn round; turn it back so
  // the words read upright.
  disc.rotation.y = Math.PI / 2;
  badge.add(disc);
  const rim = new THREE.Mesh(new THREE.TorusGeometry(0.5, 0.022, 16, 96), metal);
  badge.add(rim);
  const pin = new THREE.Mesh(new THREE.CylinderGeometry(0.008, 0.008, 0.62, 8), metal);
  pin.rotation.z = Math.PI / 2;
  pin.position.set(0, 0.1, -0.06);
  badge.add(pin);
  const clasp = new THREE.Mesh(new RoundedBoxGeometry(0.1, 0.05, 0.04, 2, 0.01), metal);
  clasp.position.set(0.3, 0.1, -0.05);
  badge.add(clasp);
  spin.add(badge);
  const floor = contactShadow(1.2, 0.5, 0.35);
  floor.position.y = -0.72;
  group.add(floor);

  const sizes = { medium: 0.82, large: 1 };
  return {
    group, spin, motion: 'spin',
    view: { dir: [0.1, 0.08, 1], target: [0, -0.04, 0], radius: 0.78 },
    apply(key, value) {
      picks[key] = value;
      if (key === 'colour') face.redraw();
    },
    update(time, dt) {
      const s = damp(badge.scale.x, sizes[picks.size] || 1, 6, dt);
      badge.scale.setScalar(s);
      badge.position.y = ctx.reduced ? 0 : Math.sin(time * 1.4) * 0.03;
    },
  };
}

/** Any service without a scene of its own: its photo on a floating card. */
function cardScene(ctx, service) {
  const group = new THREE.Group();
  const spin = new THREE.Group();
  group.add(spin);
  const front = new THREE.MeshStandardMaterial({ color: 0x222226, roughness: 0.5 });
  const card = new THREE.Mesh(new RoundedBoxGeometry(1.3, 0.95, 0.04, 4, 0.03), [
    front, front, front, front,
    new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 0.45 }), front,
  ]);
  spin.add(card);
  const art = canvasTexture(1024, 748, (g, w, h) => {
    g.fillStyle = '#141416';
    g.fillRect(0, 0, w, h);
    drawContained(g, ctx.logo.image, w * 0.2, h * 0.2, w * 0.6, h * 0.45);
    g.fillStyle = '#fff';
    g.textAlign = 'center';
    g.font = `${fitFont(g, service.name.toUpperCase(), w * 0.8, 70)}px ${DISPLAY_FONT}`;
    g.fillText(service.name.toUpperCase(), w / 2, h * 0.8);
  }, ctx.renderer);
  art.redraw();
  card.material[4].map = art;
  if (service.image) {
    new THREE.TextureLoader().setCrossOrigin('anonymous').load(service.image, (photo) => {
      photo.colorSpace = THREE.SRGBColorSpace;
      const imageAspect = photo.image.width / photo.image.height;
      const aspect = 1.3 / 0.95;
      if (imageAspect > aspect) { photo.repeat.set(aspect / imageAspect, 1); photo.offset.x = (1 - photo.repeat.x) / 2; }
      else { photo.repeat.set(1, imageAspect / aspect); photo.offset.y = (1 - photo.repeat.y) / 2; }
      card.material[4].map = photo;
      card.material[4].needsUpdate = true;
    }, undefined, () => {});
  }
  const floor = contactShadow(1.6, 0.6, 0.4);
  floor.position.y = -0.7;
  group.add(floor);
  return {
    group, spin, motion: 'sway',
    view: { dir: [0.3, 0.1, 1], target: [0, 0, 0], radius: 0.9 },
    apply() {},
    update(time) { card.position.y = ctx.reduced ? 0 : Math.sin(time * 1.2) * 0.04; },
  };
}

const BUILDERS = {
  tees: teesScene, jersey: jerseyScene, banner: bannerScene, sticker: stickerScene,
  bottle: bottleScene, car: carScene, window: windowScene, canvas: canvasPrintScene,
  pullup: pullupScene, badge: badgeScene, card: cardScene,
};

// ===========================================================================
// The views: one renderer, one fixed canvas, a scene and camera per card
// ===========================================================================

export function init({ root, config, quality = 'high' }) {
  // Decode the car now, while the page settles, so it is ready by the time
  // its card or its turn in the hero comes up.
  if (config.car && config.services.some((s) => s.scene === 'car')) {
    loadCar(config.car).catch(() => {}); // its scene reports a failure itself
  }
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  // 1.5x is sharp on a retina screen at well under half the pixels of 2x.
  // Lowered to 1 at run time if the device cannot keep up (see loop()).
  let pixelRatio = Math.min(window.devicePixelRatio || 1, quality === 'high' ? 1.5 : 1.25);
  const renderer = new THREE.WebGLRenderer({
    alpha: true, antialias: quality === 'high', powerPreference: 'high-performance',
  });
  renderer.setPixelRatio(pixelRatio);
  renderer.toneMapping = THREE.NeutralToneMapping; // keeps the brand colours true
  renderer.toneMappingExposure = 1.05;
  renderer.setClearColor(0x000000, 0);
  const buffer = { width: 0, height: 0 };

  const pmrem = new THREE.PMREMGenerator(renderer);
  const environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;

  // Prints are drawn with the logo in them, so scenes wait for it (below).
  let logoLoaded;
  const logoReady = new Promise((resolve) => { logoLoaded = resolve; });
  const logo = new THREE.TextureLoader().load(config.logo, logoLoaded, undefined, logoLoaded);
  logo.colorSpace = THREE.SRGBColorSpace;
  logo.anisotropy = 8;

  /** slug -> everything one card's view needs. */
  const views = new Map();
  config.services.forEach((service) => {
    const element = root.querySelector(`[data-showcase-view="${service.slug}"]`);
    if (!element) return;
    const canvas = element.querySelector('.showcase-view-canvas');
    views.set(service.slug, {
      service, element, canvas, context: canvas.getContext('2d'),
      card: element.closest('.showcase-card') || element,
      instance: null, visible: false, width: 0, height: 0,
    });
  });

  function studio() {
    const scene = new THREE.Scene();
    scene.environment = environment;
    scene.environmentIntensity = 0.9;
    const key = new THREE.DirectionalLight(0xffffff, 1.6);
    key.position.set(3, 4, 3);
    const rim = new THREE.DirectionalLight(0x7fd8ff, 0.9);
    rim.position.set(-4, 2, -3);
    const warm = new THREE.DirectionalLight(0xffd27a, 0.5);
    warm.position.set(2, -1, 4);
    scene.add(key, rim, warm);
    return scene;
  }

  function build(view) {
    if (view.instance) return;
    const { element, service } = view;
    const progressBar = element.querySelector('[data-showcase-progress]');
    const ctx = {
      renderer, logo, quality, reduced, config,
      progress(p) { if (progressBar) progressBar.style.width = `${Math.round(p * 100)}%`; },
    };
    const instance = (BUILDERS[service.scene] || cardScene)(ctx, service);
    view.instance = instance;
    view.scene = studio();
    view.scene.add(instance.group);
    view.camera = new THREE.PerspectiveCamera(30, 1, 0.05, 50);
    view.lookAt = new THREE.Vector3();
    view.lean = new THREE.Vector2();
    view.yaw = 0;
    view.yawTarget = 0;
    view.base = 0;
    view.presence = reduced ? 1 : 0;
    view.lastMove = 0;
    view.ready = false;
    instance.group.scale.setScalar(0.001);
    element.setAttribute('data-3d', 'loading');
    // Shown only once its shaders are compiled and its pictures are on the
    // GPU (warm), so its first frame never stalls the page.
    Promise.resolve(instance.ready)
      .then(() => warm(view.scene, view.camera))
      .then(() => {
        view.ready = true; // data-3d="ready" once its first frame is drawn
      }, (error) => {
        element.setAttribute('data-3d', 'failed'); // the photo stays
        if (window.console) console.warn('Showcase scene failed:', service.slug, error);
      });
    bindInput(view);
  }

  /** Camera framing: far enough back that the scene's radius fits the frame. */
  function goal(view, aspect) {
    const { dir, target, radius } = view.instance.view;
    const vertical = THREE.MathUtils.degToRad(view.camera.fov) / 2;
    const horizontal = Math.atan(Math.tan(vertical) * aspect);
    const distance = radius / Math.sin(Math.min(vertical, horizontal));
    const position = new THREE.Vector3(...dir).normalize().multiplyScalar(distance).add(new THREE.Vector3(...target));
    // A touch of lean towards the pointer.
    position.x += view.lean.x * radius * 0.12;
    position.y -= view.lean.y * radius * 0.08;
    return { position, target: new THREE.Vector3(...target) };
  }

  // --- input: drag to turn, tap to pick, hover to lean --------------------
  const raycaster = new THREE.Raycaster();
  function bindInput(view) {
    const { element } = view;
    const pointer = { down: false, x: 0, moved: 0 };
    element.addEventListener('pointerdown', (event) => {
      pointer.down = true;
      pointer.x = event.clientX;
      pointer.moved = 0;
      element.setPointerCapture(event.pointerId);
    });
    element.addEventListener('pointermove', (event) => {
      const rect = element.getBoundingClientRect();
      view.lean.set(((event.clientX - rect.left) / rect.width) * 2 - 1, ((event.clientY - rect.top) / rect.height) * 2 - 1);
      if (!pointer.down) return;
      const dx = event.clientX - pointer.x;
      pointer.x = event.clientX;
      pointer.moved += Math.abs(dx);
      view.lastMove = performance.now();
      view.yawTarget += dx * 0.008;
    });
    element.addEventListener('pointerleave', () => view.lean.set(0, 0));
    element.addEventListener('pointerup', (event) => {
      if (!pointer.down) return;
      pointer.down = false;
      if (pointer.moved < 6) tap(view, event);
    });
    element.addEventListener('pointercancel', () => { pointer.down = false; });
    view.pointer = pointer;
  }

  function tap(view, event) {
    if (!view.instance.pick || !view.ready) return;
    const rect = view.element.getBoundingClientRect();
    raycaster.setFromCamera(new THREE.Vector2(
      ((event.clientX - rect.left) / rect.width) * 2 - 1,
      -((event.clientY - rect.top) / rect.height) * 2 + 1
    ), view.camera);
    const choice = view.instance.pick(raycaster);
    if (!choice) return;
    view.service.picks[choice.key] = choice.value;
    window.dispatchEvent(new CustomEvent('showcase:stage-pick', { detail: { slug: view.service.slug, ...choice } }));
  }

  window.addEventListener('showcase:pick', (event) => {
    const { slug, key, value } = event.detail;
    const view = views.get(slug);
    if (!view) return;
    view.service.picks[key] = value;
    if (view.instance) view.instance.apply(key, value);
  });
  // The hero follows the choices made in the cards (a colour picked, a tee
  // tapped on the rail), so the two always show the same thing.
  ['showcase:pick', 'showcase:stage-pick'].forEach((name) => {
    window.addEventListener(name, (event) => {
      const show = hero && hero.shows.get(event.detail.slug);
      if (!show) return;
      show.service.picks[event.detail.key] = event.detail.value;
      show.instance.apply(event.detail.key, event.detail.value);
    });
  });

  // --- sizes and visibility, observed rather than measured each frame -----
  // Nothing in the frame loop reads layout, so it never forces the browser
  // to recalculate styles while the page is scrolling.
  const byElement = new Map([...views.values()].map((v) => [v.element, v]));
  const sizes = new ResizeObserver((entries) => {
    entries.forEach((entry) => {
      const view = byElement.get(entry.target);
      if (!view) return;
      view.width = Math.round(entry.contentRect.width);
      view.height = Math.round(entry.contentRect.height);
      view.canvas.width = Math.round(view.width * pixelRatio);
      view.canvas.height = Math.round(view.height * pixelRatio);
    });
  });
  const ahead = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (entry.isIntersecting) later(() => build(byElement.get(entry.target)), true);
    });
  }, { rootMargin: '900px 0px' });
  const onScreen = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      const view = byElement.get(entry.target);
      view.visible = entry.isIntersecting;
      if (view.visible && view.instance && view.instance.onEnter && !view.entered) {
        view.entered = true;
        view.instance.onEnter();
      }
      if (!view.visible) view.entered = false;
    });
  });
  // The entrance plays as the card itself fades in (inkpro.js reveals cards
  // on scroll), not while it is still invisible.
  const revealed = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (!entry.isIntersecting) return;
      byElement.get(entry.target.querySelector('[data-showcase-view]')).revealed = true;
      revealed.unobserve(entry.target);
    });
  }, { rootMargin: '0px 0px -12% 0px' });

  /** Drops to 1x resolution, for a device that is struggling to hold 60fps. */
  function lowerResolution() {
    pixelRatio = 1;
    renderer.setPixelRatio(1);
    renderer.setSize(buffer.width, buffer.height, false);
    views.forEach((view) => {
      view.canvas.width = view.width;
      view.canvas.height = view.height;
    });
    if (hero) {
      hero.canvas.width = hero.width;
      hero.canvas.height = hero.height;
    }
  }

  // While the page is scrolling, the 3D keeps moving but costs no more than
  // one card a frame: the hero draws every frame, and the visible cards take
  // turns (a card's very first frame jumps the queue, so none arrives
  // blank). Each card's motion is timed from its own last draw, so taking
  // turns lowers its frame rate, never its speed.
  let lastScroll = 0;
  let turn = 0;
  window.addEventListener('scroll', () => { lastScroll = performance.now(); }, { passive: true });

  // --- work that would cost a frame waits for a quiet moment ---------------
  // Building a scene, compiling its shaders and uploading its pictures each
  // take tens to hundreds of milliseconds. Done as a card scrolls in, they
  // stall the scroll; so they are queued and done one at a time, when the
  // browser is idle and the page has not scrolled for a moment.
  const jobs = [];
  let pumping = false;
  const whenIdle = window.requestIdleCallback
    ? (fn) => window.requestIdleCallback(fn, { timeout: 2000 })
    : (fn) => setTimeout(fn, 50);
  function later(job, first) {
    if (first) jobs.unshift(job); else jobs.push(job);
    if (pumping) return;
    pumping = true;
    whenIdle(function run() {
      if (performance.now() - lastScroll < 300) { setTimeout(() => whenIdle(run), 120); return; }
      const next = jobs.shift();
      if (next) next();
      if (jobs.length) whenIdle(run); else pumping = false;
    });
  }
  /** Compiles a scene's shaders in the background (compileAsync lets the
   * driver do it off the main thread), uploads its textures one per quiet
   * moment, then draws it once, unseen, in another (which sends its shapes
   * to the GPU). Resolves when its first real frame will draw without a
   * stall. */
  function warm(scene, camera) {
    return renderer.compileAsync(scene, camera).then(() => new Promise((resolve) => {
      const textures = new Set();
      scene.traverse((object) => {
        if (!object.material) return;
        [].concat(object.material).forEach((material) => {
          Object.values(material).forEach((value) => { if (value && value.isTexture) textures.add(value); });
        });
      });
      const list = [...textures];
      // Nothing is culled for the rehearsal: the camera is not in place yet,
      // and every shape must be drawn once to reach the GPU.
      function rehearse() {
        const culled = [];
        scene.traverse((object) => {
          if (object.frustumCulled) { culled.push(object); object.frustumCulled = false; }
        });
        renderer.setViewport(0, 0, 1, 1);
        renderer.render(scene, camera);
        culled.forEach((object) => { object.frustumCulled = true; });
        resolve();
      }
      later(function upload() {
        if (list.length) renderer.initTexture(list.shift());
        later(list.length ? upload : rehearse, true);
      }, true);
    }));
  }
  const slow = { frames: 0, total: 0, checked: false };

  const clock = new THREE.Clock();
  function loop() {
    requestAnimationFrame(loop);
    const dt = Math.min(clock.getDelta(), 0.05);
    const time = clock.elapsedTime;
    if (document.hidden) return;

    const drawable = [...views.values()].filter((v) => v.visible && v.instance && v.ready && v.width && v.height);
    if (hero && hero.visible && hero.width && hero.height) drawable.unshift(hero);
    if (!drawable.length) return;

    // Two seconds of drawing at under ~45fps: halve the pixels, once.
    if (!slow.checked && pixelRatio > 1) {
      slow.frames += 1;
      slow.total += dt;
      if (slow.frames === 120) {
        slow.checked = true;
        if (slow.total / slow.frames > 1 / 45) lowerResolution();
      }
    }

    const scrolling = performance.now() - lastScroll < 150;
    const cards = drawable.filter((v) => v !== hero);
    const turnCard = cards.find((v) => !v.drawn) || cards[turn++ % (cards.length || 1)];
    const frameDt = dt; // each card below shadows dt with its own
    drawable.forEach((view) => {
      if (view === hero) { drawHero(time, frameDt); return; }
      if (scrolling && view !== turnCard) return;
      // Time since this card last drew, not since the last frame.
      const dt = Math.min(view.drawnAt === undefined ? 0 : time - view.drawnAt, 0.1);
      view.drawnAt = time;
      const { instance, camera } = view;
      const { width, height } = view;

      // Grow the shared drawing buffer if this view is the largest yet.
      if (width > buffer.width || height > buffer.height) {
        buffer.width = Math.max(buffer.width, width);
        buffer.height = Math.max(buffer.height, height);
        renderer.setSize(buffer.width, buffer.height, false);
      }
      const aspect = width / height;
      if (Math.abs(camera.aspect - aspect) > 1e-3) {
        camera.aspect = aspect;
        camera.updateProjectionMatrix();
      }
      const framing = goal(view, aspect);
      const glide = view.framed && !reduced ? 4 : 1000;
      view.framed = true;
      ['x', 'y', 'z'].forEach((axis) => {
        camera.position[axis] = damp(camera.position[axis], framing.position[axis], glide, dt);
        view.lookAt[axis] = damp(view.lookAt[axis], framing.target[axis], glide, dt);
      });
      camera.lookAt(view.lookAt);

      // Entrance: rises and turns into place the first time it is seen.
      if (view.revealed) view.presence = reduced ? 1 : damp(view.presence, 1, 3.5, dt);
      const p = view.presence;
      instance.group.scale.setScalar(0.8 + 0.2 * p);
      instance.group.position.y = (1 - p) * -0.3;
      instance.group.rotation.y = (1 - p) * -0.9;

      const idle = !view.pointer.down && performance.now() - view.lastMove > 2500;
      if (idle && !reduced) {
        if (instance.motion === 'spin') view.yawTarget += dt * 0.35;
        if (instance.motion === 'sway') {
          view.yawTarget = damp(view.yawTarget, Math.sin(time * 0.45 + view.service.slug.length) * 0.32, 0.8, dt);
        }
      }
      view.yaw = damp(view.yaw, view.yawTarget, 6, dt);
      // baseYaw: a resting angle the scene asks for (the shop window turns
      // round to show the inside view).
      view.base = damp(view.base, instance.baseYaw || 0, 3, dt);
      instance.spin.rotation.y = view.yaw + view.base;
      instance.update(time, dt);

      // Draw in the buffer's top-left corner (WebGL counts from the bottom),
      // then copy that corner into the card's own canvas.
      renderer.setViewport(0, buffer.height - height, width, height);
      renderer.render(view.scene, camera);
      const w = view.canvas.width;
      const h = view.canvas.height;
      view.context.clearRect(0, 0, w, h);
      view.context.drawImage(renderer.domElement, 0, 0, w, h, 0, 0, w, h);
      if (!view.drawn) {
        view.drawn = true;
        view.element.setAttribute('data-3d', 'ready');
      }
    });
  }

  // --- the hero: the cards' scenes, one service at a time -----------------
  const heroElement = document.querySelector('[data-hero-stage]');
  const picker = window.inkHero;
  const hero = heroElement && picker && picker.items.length ? {
    element: heroElement,
    canvas: heroElement.querySelector('.hb-canvas'),
    shows: new Map(), active: null,
    width: 0, height: 0, visible: false,
    pointer: { down: false, x: 0 }, lean: new THREE.Vector2(),
  } : null;

  /** The hero's own copy of a service's scene, built on first use. */
  function heroShow(slug) {
    if (hero.shows.has(slug)) return hero.shows.get(slug);
    const base = config.services.find((s) => s.slug === slug)
      || { slug, name: slug, scene: 'card', image: '', picks: {}, choices: {} };
    const card = views.get(slug);
    const service = { ...base, picks: { ...(card ? card.service.picks : base.picks) } };
    const ctx = { renderer, logo, quality, reduced, config, progress() {} };
    const instance = (BUILDERS[service.scene] || cardScene)(ctx, service);
    const show = {
      service, instance, scene: studio(), camera: new THREE.PerspectiveCamera(30, 1, 0.05, 50),
      lookAt: new THREE.Vector3(), lean: hero.lean, framed: false,
      yaw: 0, yawTarget: 0, base: 0, presence: 0, lastMove: 0, ready: !instance.ready,
    };
    show.scene.add(instance.group);
    instance.group.scale.setScalar(0.001);
    show.ready = false;
    Promise.resolve(instance.ready)
      .then(() => warm(show.scene, show.camera))
      .then(() => { show.ready = true; }, () => { show.failed = true; });
    hero.shows.set(slug, show);
    return show;
  }

  /** Where the model goes in the stage: clear of the headline panel on the
   * left and the picker at the bottom right on a wide screen; the whole
   * stage on a phone, where both sit below it. */
  function heroRect(width, height) {
    if (width / height < 1.15) return { x: 0, y: 0, w: width, h: height };
    const left = width / height > 1.5 ? 0.45 : 0.36;
    return {
      x: Math.round(width * left), y: Math.round(height * 0.04),
      w: Math.round(width * (0.985 - left)), h: Math.round(height * 0.74),
    };
  }

  function drawHero(time, dt) {
    // The countdown waits while the visitor drags, or a model is still loading.
    picker.tick(dt, hero.pointer.down || !(hero.active && hero.active.ready));
    const wanted = picker.items[picker.cur].slug;
    if (!hero.active) {
      hero.active = heroShow(wanted);
      hero.active.yaw = hero.active.yawTarget = 0;
    }
    let show = hero.active;
    // A new service: the one on stage bows out quickly, then the next comes in.
    const leaving = show.service.slug !== wanted;
    if (leaving && (show.presence < 0.03 || !show.ready)) {
      show.presence = 0;
      show = hero.active = heroShow(wanted);
      show.yaw = show.yawTarget = 0;
      show.presence = 0;
      show.entered = false;
    }
    const going = show.service.slug !== wanted;
    if (show.ready && !going && !show.entered) {
      show.entered = true;
      if (show.instance.onEnter) show.instance.onEnter();
      hero.element.setAttribute('data-3d', 'ready');
    }
    // Build the next one while this one is on show, so it is ready in time.
    if (show.presence > 0.95) {
      const next = picker.items[(picker.cur + 1) % picker.items.length].slug;
      if (!hero.shows.has(next) && !hero.queued) {
        hero.queued = true;
        later(() => { heroShow(next); hero.queued = false; });
      }
    }

    const { instance, camera } = show;
    const rect = heroRect(hero.width, hero.height);
    if (rect.w > buffer.width || rect.h > buffer.height) {
      buffer.width = Math.max(buffer.width, rect.w);
      buffer.height = Math.max(buffer.height, rect.h);
      renderer.setSize(buffer.width, buffer.height, false);
    }
    const aspect = rect.w / rect.h;
    if (Math.abs(camera.aspect - aspect) > 1e-3) {
      camera.aspect = aspect;
      camera.updateProjectionMatrix();
    }
    const framing = goal(show, aspect);
    const glide = show.framed && !reduced ? 4 : 1000;
    show.framed = true;
    ['x', 'y', 'z'].forEach((axis) => {
      camera.position[axis] = damp(camera.position[axis], framing.position[axis], glide, dt);
      show.lookAt[axis] = damp(show.lookAt[axis], framing.target[axis], glide, dt);
    });
    camera.lookAt(show.lookAt);

    const target = going || !show.ready ? 0 : 1;
    show.presence = reduced ? target : damp(show.presence, target, going ? 10 : 3.5, dt);
    const p = show.presence;
    instance.group.scale.setScalar(Math.max(0.001, p < 0.01 ? 0.001 : 0.8 + 0.2 * p));
    instance.group.position.y = (1 - p) * -0.3;
    instance.group.rotation.y = (1 - p) * -0.9;

    const idle = !hero.pointer.down && performance.now() - show.lastMove > 2500;
    if (idle && !reduced) {
      if (instance.motion === 'spin') show.yawTarget += dt * 0.35;
      if (instance.motion === 'sway') {
        show.yawTarget = damp(show.yawTarget, Math.sin(time * 0.45 + show.service.slug.length) * 0.32, 0.8, dt);
      }
    }
    show.yaw = damp(show.yaw, show.yawTarget, 6, dt);
    show.base = damp(show.base, instance.baseYaw || 0, 3, dt);
    instance.spin.rotation.y = show.yaw + show.base;
    instance.update(time, dt);

    const context = hero.context;
    context.clearRect(0, 0, hero.canvas.width, hero.canvas.height);
    if (p < 0.01) return;
    renderer.setViewport(0, buffer.height - rect.h, rect.w, rect.h);
    renderer.render(show.scene, camera);
    const w = Math.round(rect.w * pixelRatio);
    const h = Math.round(rect.h * pixelRatio);
    context.drawImage(renderer.domElement, 0, 0, w, h,
      Math.round(rect.x * pixelRatio), Math.round(rect.y * pixelRatio), w, h);
  }

  if (hero) {
    hero.context = hero.canvas.getContext('2d');
    const { element, pointer } = hero;
    element.addEventListener('pointerdown', (event) => {
      pointer.down = true;
      pointer.x = event.clientX;
      element.setPointerCapture(event.pointerId);
    });
    element.addEventListener('pointermove', (event) => {
      const rect = element.getBoundingClientRect();
      hero.lean.set(((event.clientX - rect.left) / rect.width) * 2 - 1, ((event.clientY - rect.top) / rect.height) * 2 - 1);
      if (!pointer.down || !hero.active) return;
      hero.active.yawTarget += (event.clientX - pointer.x) * 0.008;
      hero.active.lastMove = performance.now();
      pointer.x = event.clientX;
    });
    element.addEventListener('pointerleave', () => hero.lean.set(0, 0));
    const release = () => { pointer.down = false; };
    element.addEventListener('pointerup', release);
    element.addEventListener('pointercancel', release);
    new ResizeObserver(([entry]) => {
      hero.width = Math.round(entry.contentRect.width);
      hero.height = Math.round(entry.contentRect.height);
      hero.canvas.width = Math.round(hero.width * pixelRatio);
      hero.canvas.height = Math.round(hero.height * pixelRatio);
    }).observe(element);
    new IntersectionObserver(([entry]) => { hero.visible = entry.isIntersecting; }).observe(element);
    element.setAttribute('data-3d', 'loading');
  }

  // Text is drawn in the display face; wait (briefly) for it to be ready.
  const fonts = document.fonts && document.fonts.load
    ? Promise.race([document.fonts.load(`80px ${DISPLAY_FONT}`), new Promise((r) => setTimeout(r, 1500))])
    : Promise.resolve();
  Promise.all([fonts, logoReady]).then(() => {
    views.forEach((view) => {
      sizes.observe(view.element);
      ahead.observe(view.element);
      later(() => build(view)); // in page order, ready before it is reached
      onScreen.observe(view.element);
      revealed.observe(view.card);
    });
    loop();
  });
}
