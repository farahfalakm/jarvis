/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,jsx}"],
  theme: {
    extend: {
      colors: {
        wine: "#641E35",
        "dark-wine": "#481426",
        "rich-wine": "#762B46",
        cream: "#F5F0E7",
        beige: "#E8DED0",
        ink: "#151313",
        charcoal: "#292326",
      },
      fontFamily: {
        editorial: ["Playfair Display", "Georgia", "serif"],
        sans: ["DM Sans", "Arial", "sans-serif"],
      },
    },
  },
  plugins: [],
};
