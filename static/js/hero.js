/* The homepage hero's service picker (templates/inkpro3d/_hero.html).
 *
 * The template renders the first service, the links and the buttons, so the
 * picker works before, and without, the 3D: this script moves the name,
 * price, links, counter, dots and fallback photo on to the chosen service.
 * The 3D (showcase3d.js) reads window.inkHero to know which service to show,
 * and calls tick() each frame it draws the hero: the picker moves on every
 * DUR seconds only while the 3D is drawing it, holds (its dot full) while
 * the visitor hovers or focuses it, and never moves by itself under
 * prefers-reduced-motion.
 */
(function () {
  'use strict';

  function init() {
    var side = document.getElementById('hb-side');
    var data = document.getElementById('hero-items');
    if (!side || !data) return;
    var items = JSON.parse(data.textContent);
    if (!items.length) return;

    var $ = function (id) { return document.getElementById(id); };
    var dots = Array.prototype.slice.call($('hb-dots').children);
    var photo = $('hb-photo');
    var still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    var DUR = 6;
    var cur = 0;
    var since = 0;
    var hold = 0;

    function go(i, user) {
      cur = (i + items.length) % items.length;
      since = 0;
      var item = items[cur];
      $('hb-n').textContent = item.name;
      $('hb-p').textContent = item.price;
      $('hb-c').href = item.card;
      $('hb-q').href = item.quote;
      $('hb-i').textContent = String(cur + 1).padStart(2, '0');
      if (photo) {
        photo.hidden = !item.image;
        if (item.image) photo.src = item.image;
      }
      dots.forEach(function (dot, j) {
        dot.setAttribute('aria-pressed', String(j === cur));
        dot.style.removeProperty('--p');
      });
      if (user) $('hb-prod').setAttribute('aria-live', 'polite');
    }

    dots.forEach(function (dot, i) {
      dot.addEventListener('click', function () { go(i, true); });
    });
    $('hb-prev').addEventListener('click', function () { go(cur - 1, true); });
    $('hb-next').addEventListener('click', function () { go(cur + 1, true); });
    $('hb-dots').addEventListener('keydown', function (event) {
      var step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
      if (!step) return;
      event.preventDefault();
      go(cur + step, true);
      dots[cur].focus();
    });
    side.addEventListener('pointerenter', function () { hold |= 1; });
    side.addEventListener('pointerleave', function () { hold &= ~1; });
    side.addEventListener('focusin', function () { hold |= 2; });
    side.addEventListener('focusout', function (event) {
      if (!side.contains(event.relatedTarget)) hold &= ~2;
    });

    window.inkHero = {
      items: items,
      get cur() { return cur; },
      tick: function (dt, busy) {
        if (still) return;
        if (busy) since = 0;
        else if (!hold) since += dt;
        if (since >= DUR) { go(cur + 1); return; }
        dots[cur].style.setProperty('--p', hold ? 1 : (since / DUR).toFixed(3));
      },
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
