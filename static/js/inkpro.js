/* InkPro front-end behaviour: scroll reveals, counters and micro-interactions.
 *
 * Everything degrades safely. If GSAP fails to load from the CDN, or the
 * visitor prefers reduced motion, the reveal classes are cleared immediately
 * so no content is left invisible.
 */
(function () {
  'use strict';

  var reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function showEverything() {
    document.querySelectorAll('.reveal').forEach(function (el) {
      el.style.opacity = 1;
      el.style.transform = 'none';
    });
  }

  function initReveals() {
    if (typeof gsap === 'undefined' || typeof ScrollTrigger === 'undefined' || reduced) {
      showEverything();
      return;
    }
    gsap.registerPlugin(ScrollTrigger);
    document.documentElement.classList.add('reveal-ready');

    // Group reveals by their nearest [data-reveal-group] so cards stagger in
    // together rather than one long chain down the page.
    document.querySelectorAll('[data-reveal-group]').forEach(function (group) {
      var items = group.querySelectorAll('.reveal');
      if (!items.length) return;
      gsap.to(items, {
        opacity: 1,
        y: 0,
        duration: 0.7,
        ease: 'power3.out',
        stagger: 0.08,
        scrollTrigger: { trigger: group, start: 'top 82%', once: true },
      });
    });

    // Standalone reveals not inside a group.
    document.querySelectorAll('.reveal').forEach(function (el) {
      if (el.closest('[data-reveal-group]')) return;
      gsap.to(el, {
        opacity: 1,
        y: 0,
        duration: 0.7,
        ease: 'power3.out',
        scrollTrigger: { trigger: el, start: 'top 88%', once: true },
      });
    });

    // Gentle parallax on anything tagged for it.
    document.querySelectorAll('[data-parallax]').forEach(function (el) {
      var depth = parseFloat(el.dataset.parallax) || 0.2;
      gsap.to(el, {
        yPercent: depth * -18,
        ease: 'none',
        scrollTrigger: { trigger: el, start: 'top bottom', end: 'bottom top', scrub: true },
      });
    });
  }

  /* Animated stat counters. */
  function initCounters() {
    var counters = document.querySelectorAll('[data-count-to]');
    if (!counters.length) return;

    function run(el) {
      var target = parseFloat(el.dataset.countTo) || 0;
      var suffix = el.dataset.countSuffix || '';
      if (reduced) {
        el.textContent = target.toLocaleString() + suffix;
        return;
      }
      var start = performance.now();
      var duration = 1600;
      function tick(now) {
        var progress = Math.min((now - start) / duration, 1);
        // easeOutExpo, so the number lands rather than crawls.
        var eased = progress === 1 ? 1 : 1 - Math.pow(2, -10 * progress);
        el.textContent = Math.round(target * eased).toLocaleString() + suffix;
        if (progress < 1) requestAnimationFrame(tick);
      }
      requestAnimationFrame(tick);
    }

    if (!('IntersectionObserver' in window)) {
      counters.forEach(run);
      return;
    }
    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) {
          run(entry.target);
          observer.unobserve(entry.target);
        }
      });
    }, { threshold: 0.4 });
    counters.forEach(function (el) { observer.observe(el); });
  }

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

  /* Hero entrance — the press "stamping" the wordmark down. */
  function initHero() {
    var hero = document.querySelector('[data-hero]');
    if (!hero || typeof gsap === 'undefined' || reduced) return;
    var timeline = gsap.timeline({ defaults: { ease: 'power4.out' } });
    timeline
      .from(hero.querySelectorAll('[data-hero-line]'), {
        yPercent: 110, opacity: 0, duration: 0.9, stagger: 0.1,
      })
      .from(hero.querySelectorAll('[data-hero-fade]'), {
        y: 20, opacity: 0, duration: 0.7, stagger: 0.08,
      }, '-=0.5')
      .from(hero.querySelectorAll('[data-hero-blob]'), {
        scale: 0.4, opacity: 0, duration: 1.2, stagger: 0.12, ease: 'elastic.out(1, 0.6)',
      }, '-=0.8');
  }

  /* Smooth scrolling (Lenis), public pages only: staff templates do not load
   * the library, so `window.Lenis` is missing there and this is a no-op.
   *
   * Lenis eases the real window scroll, so `window.scrollY`, Alpine's
   * @scroll.window and ScrollTrigger all keep working; GSAP's ticker drives
   * it so ScrollTrigger reads the eased position on the same frame. The page
   * is exposed as `window.inkLenis` for the lightbox (stop/start) and the 3D
   * layer (which skips its own smoothing when Lenis is present). */
  function initSmoothScroll() {
    if (typeof Lenis === 'undefined' || reduced) return;

    // CSS smooth scrolling fights Lenis; staff pages keep the class.
    document.documentElement.classList.remove('scroll-smooth');

    var hasGsap = typeof gsap !== 'undefined';
    // lerp: the share of the remaining distance covered each frame. 0.1 (the
    // default) read as lag on long pages; this still glides but keeps up.
    var lenis = new Lenis({ lerp: 0.14, wheelMultiplier: 1, autoRaf: !hasGsap });
    window.inkLenis = lenis;

    if (hasGsap) {
      gsap.ticker.add(function (time) { lenis.raf(time * 1000); });
      gsap.ticker.lagSmoothing(0);
      if (typeof ScrollTrigger !== 'undefined') lenis.on('scroll', ScrollTrigger.update);
    }

    // In-page links glide to their target, clear of the fixed header with a
    // little room to spare, and still move keyboard focus there (the skip
    // link depends on that). The target's place is read from the layout
    // (offsetTop), not from the screen: a card still sliding up as it is
    // revealed would otherwise end the glide part-hidden under the header.
    document.addEventListener('click', function (event) {
      var link = event.target.closest('a[href^="#"]');
      if (!link || link.getAttribute('href').length < 2) return;
      var target = document.getElementById(decodeURIComponent(link.getAttribute('href').slice(1)));
      if (!target) return;
      event.preventDefault();
      var header = document.querySelector('header');
      var top = 0;
      for (var el = target; el; el = el.offsetParent) top += el.offsetTop;
      lenis.scrollTo(Math.max(0, top - (header ? header.offsetHeight + 16 : 0)));
      if (!target.hasAttribute('tabindex')) target.setAttribute('tabindex', '-1');
      target.focus({ preventScroll: true });
      history.pushState(null, '', link.getAttribute('href'));
    });
  }

  function init() {
    initSmoothScroll();
    initReveals();
    initCounters();
    initSplatter();
    initHero();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  // Re-run reveals for content HTMX swaps in after the initial load.
  document.body && document.body.addEventListener('htmx:afterSwap', function () {
    if (window.inkLenis) window.inkLenis.resize();
    if (typeof ScrollTrigger !== 'undefined') ScrollTrigger.refresh();
  });
})();
