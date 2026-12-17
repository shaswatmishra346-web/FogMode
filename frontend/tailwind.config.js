/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        fogbg: "#0B1117",
        fogcard: "#131B24",
        fogelevated: "#1A2532",
        fogborder: "#243242",
      },
    },
  },
  plugins: [],
};
