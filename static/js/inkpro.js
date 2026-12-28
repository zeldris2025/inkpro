/* InkPro front-end behaviour: micro-interactions.
 *
 * Nothing here moves on scroll, on purpose: the page scrolls natively and its
 * content is simply there, with no smoothing, reveals or counters.
 */
(function () {
  'use strict';

  var reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  /* Ink splatter on primary button clicks. */
  function initSplatter() {
    if (reduced) return;
    document.addEventListener('click', function (event) {
      var trigger = event.target.closest('.ink-btn');
      if (!trigger) return;
      var splat = document.createElement('span');
      var size = 28;
      splat.className = 'ink-splat';
      splat.style.width = splat.style.height = size + 'px';
      splat.style.left = (event.clientX - size / 2) + 'px';
      splat.style.top = (event.clientY - size / 2) + 'px';
      document.body.appendChild(splat);
      setTimeout(function () { splat.remove(); }, 600);
    });
  }

  initSplatter();
})();
