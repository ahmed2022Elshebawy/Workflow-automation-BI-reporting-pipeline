/** Tailwind build for the dashboard. Rebuild after editing index.html / app.js:
 *    npx tailwindcss@3.4.17 -c dashboard/src/tailwind.config.js -i dashboard/src/input.css -o dashboard/styles.css --minify
 */
module.exports = {
  content: ["./dashboard/index.html", "./dashboard/app.js"],
  // Classes assembled at runtime (e.g. `prio-${priority}`) are invisible to the scanner.
  safelist: ["prio-Critical", "prio-High", "prio-Medium", "prio-Low", "lg:grid-cols-1", "lg:grid-cols-2", "lg:grid-cols-3"],
  theme: {
    extend: {
      colors: {
        page: "#f9f9f9",        // page plane
        ink: "#191919",         // primary ink
        muted: "#666666",       // secondary ink
        hairline: "#e7e7e7",    // gridline / borders
        axis: "#c2c2c2",
        accent: "#1b64be",      // current period / primary action (blue 550)
        "accent-soft": "#84b9f3", // prior period (blue 250)
        good: "#006c10",        // success text
        bad: "#b3261e",         // danger text (≥4.5:1)
        "st-good": "#0aac23",
        "st-warning": "#fbb315",
        "st-serious": "#f18a59",
        "st-critical": "#dc3c3d",
      },
      fontFamily: {
        sans: ["system-ui", "-apple-system", "Segoe UI", "Roboto", "Noto Sans Arabic", "Tahoma", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Consolas", "monospace"],
      },
      boxShadow: { card: "0 1px 2px rgba(16,24,40,.04), 0 1px 3px rgba(16,24,40,.06)" },
    },
  },
  plugins: [],
};
