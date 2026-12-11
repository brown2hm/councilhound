import type { Config } from "tailwindcss";
import tokens from "./lib/tokens.json";

// Colours come from lib/tokens.json (rules in DESIGN.md). Contrast is
// checked by `npm run check:contrast`; don't add a colour here directly.
const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}", "./lib/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        display: ["var(--font-display)", "Georgia", "serif"],
      },
      colors: tokens.color,
      // A flatter radius scale than Tailwind's default: records read as a
      // paper, so corners are quiet. Pills (rounded-full) are unchanged.
      borderRadius: {
        sm: "2px",
        DEFAULT: "3px",
        md: "4px",
        lg: "6px",
        xl: "8px",
        "2xl": "10px",
        "3xl": "14px",
      },
    },
  },
  plugins: [],
};
export default config;
