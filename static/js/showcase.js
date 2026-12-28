/* Homepage service showcase: the service cards' choices, and when to bring
 * in the 3D views.
 *
 * Talks to the 3D module (showcase3d.js) only through window events, so the
 * page works the same whether or not the module ever loads:
 *
 *   showcase:pick        {slug, key, value}         a choice made in a card
 *   showcase:stage-pick  {slug, key, value, label}  a choice made in a 3D view
 *                                                   (a tee tapped on the rail)
 *
 * Loaded in <head>, before Alpine's deferred script, so the component is
 * registered by the time Alpine walks the page.
 */
(function () {
  'use strict';

  document.addEventListener('alpine:init', function () {
    window.Alpine.data('showcaseItem', function (state) {
      return {
        slug: state.slug,
        picks: state.picks,
        labels: state.labels,
        names: state.names,

        init: function () {
          var self = this;
          window.addEventListener('showcase:stage-pick', function (event) {
            var d = event.detail;
            if (d.slug !== self.slug) return;
            self.picks[d.key] = d.value;
            self.labels[d.key] = d.label;
          });
        },

        pick: function (key, value, label) {
          this.picks[key] = value;
          this.labels[key] = label;
          window.dispatchEvent(new CustomEvent('showcase:pick', {
            detail: { slug: this.slug, key: key, value: value },
          }));
        },

        /** The quote builder for this service, with the picks as its brief. */
        quoteUrl: function () {
          var base = this.$root.dataset.quoteUrl;
          var self = this;
          var parts = Object.keys(this.picks)
            .filter(function (key) { return String(self.labels[key] || '').trim(); })
            .map(function (key) { return self.names[key] + ': ' + self.labels[key]; });
          if (!parts.length) return base;
          return base + '?brief=' + encodeURIComponent('From the homepage preview: ' + parts.join('; '));
        },
      };
    });
  });

  /** Starts downloading the 3D code while the page is still being read, so
   * it is already here when boot() asks for it. The browser would otherwise
   * find these files one after another: our module, then three.js inside it,
   * then its addons' own imports. Low priority, so the page's styles and
   * text still come first. The files are the ones in the page's import map. */
  function preloadModules(module) {
    var map = document.querySelector('script[type="importmap"]');
    if (!module || !map) return;
    var imports = JSON.parse(map.textContent).imports;
    [module].concat(Object.keys(imports).map(function (name) { return imports[name]; }))
      .filter(function (url) { return url.slice(-1) !== '/'; }) // a folder, not a file
      .forEach(function (url) {
        var link = document.createElement('link');
        link.rel = 'modulepreload';
        link.href = url;
        link.setAttribute('fetchpriority', 'low');
        document.head.appendChild(link);
      });
  }

  /** The car (Vehicle Decals) is by far the biggest download on the page, and
   * can be the hero's first model, so it too is fetched at once. The page
   * gives its address only when a service uses it. showcase3d.js picks the
   * bytes up from window.inkCarFile. A plain fetch, not a <link
   * rel="preload">: a preload would hold up the page's load event. */
  function prefetchCar(url) {
    if (!url || !window.fetch) return;
    window.inkCarFile = fetch(url, { priority: 'low' }).then(function (response) {
      if (!response.ok) throw new Error('car.glb: HTTP ' + response.status);
      return response.arrayBuffer();
    });
    window.inkCarFile.catch(function () {}); // the 3D falls back to loading it itself
  }

  /** Data Saver, or a 2G connection: no 3D, so nothing to download for it. */
  function sparing() {
    var connection = navigator.connection || {};
    if (connection.saveData) return 'save-data';
    if (/(^|-)2g$/.test(connection.effectiveType || '')) return 'slow-network';
    return null;
  }

  var tag = document.currentScript;
  if (tag && !sparing()) {
    preloadModules(tag.dataset.module);
    prefetchCar(tag.dataset.car);
  }

  /** Reasons to keep the photos rather than load WebGL. Mirrors the hero
   * layer's gate (inkpro3d-loader.js), minus reduced motion: the showcase
   * is driven by the visitor, and with reduced motion its scenes simply hold
   * still instead of swaying and spinning. */
  function decline() {
    if (sparing()) return sparing();
    if (navigator.deviceMemory && navigator.deviceMemory < 2) return 'low-memory';
    try {
      var probe = document.createElement('canvas');
      var gl = probe.getContext('webgl2') || probe.getContext('webgl');
      if (!gl) return 'no-webgl';
    } catch (error) {
      return 'webgl-probe-failed';
    }
    return null;
  }

  function quality() {
    var coarse = window.matchMedia('(pointer: coarse)').matches;
    var small = Math.min(window.innerWidth, window.innerHeight) < 820;
    var modest = (navigator.deviceMemory || 8) < 8 || (navigator.hardwareConcurrency || 8) < 6;
    return (coarse && small) || modest ? 'low' : 'high';
  }

  function boot(root) {
    var reason = decline();
    var hero = document.querySelector('[data-hero-stage]');
    if (reason || !window.SHOWCASE_MODULE) {
      root.setAttribute('data-3d', 'skipped:' + (reason || 'no-module'));
      if (hero) hero.setAttribute('data-3d', 'skipped');
      return;
    }
    var config = JSON.parse(document.getElementById('showcase-config').textContent);
    root.setAttribute('data-3d', 'loading');
    import(window.SHOWCASE_MODULE)
      .then(function (module) {
        module.init({
          root: root,
          config: config,
          quality: quality(),
        });
        root.setAttribute('data-3d', 'ready');
      })
      .catch(function (error) {
        // Keep the photos. A CDN hiccup must never cost a visitor the page.
        root.setAttribute('data-3d', 'failed');
        if (hero) hero.setAttribute('data-3d', 'failed');
        if (window.console) console.warn('Showcase 3D unavailable:', error);
      });
  }

  function init() {
    var root = document.querySelector('[data-showcase]');
    if (!root) return;
    if (!('IntersectionObserver' in window)) return; // photos only
    // The hero at the top shows the same scenes: with it on the page, start
    // the 3D as soon as the page has been painted once. Not on the load
    // event, which waits for every image and third-party script. (The cards'
    // scenes are built after the hero's first model is on show.)
    if (document.querySelector('[data-hero-stage]')) {
      requestAnimationFrame(function () { setTimeout(function () { boot(root); }, 0); });
      return;
    }
    // Otherwise fetch three.js only once the section is getting close.
    var near = new IntersectionObserver(function (entries) {
      if (entries.some(function (entry) { return entry.isIntersecting; })) {
        near.disconnect();
        boot(root);
      }
    }, { rootMargin: '600px 0px' });
    near.observe(root);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
