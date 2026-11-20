// adapters/vane_adapter/fonts-offline.cjs
// Purpose: What Next.js's build is answered with for each Google Fonts stylesheet it asks for
//   (its NEXT_FONT_GOOGLE_MOCKED_RESPONSES setting: a module mapping each stylesheet URL to its
//   CSS), so the build reaches no network: a face that names the font and loads no file. The
//   font is Vane's web UI's only, which Haskap never serves.
// Used by: Vane's install (adapters/vane_adapter/manifest.yaml install.build_env).

module.exports = new Proxy({}, {
  get: (_target, url) => (typeof url === 'string'
    ? "@font-face { font-family: 'Montserrat'; font-style: normal; font-weight: 400; src: local('Montserrat'); }\n"
    : undefined),
});
