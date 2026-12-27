import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    // Body text is 14px (`text-base`); nothing in new code goes below 12px (`text-xs`).
    fontSize: {
      xs: ["0.75rem", "1rem"],
      sm: ["0.8125rem", "1.25rem"],
      base: ["0.875rem", "1.375rem"],
      lg: ["1rem", "1.5rem"],
      xl: ["1.25rem", "1.75rem"],
      "2xl": ["1.5rem", "2rem"],
    },
    extend: {
      colors: {
        canvas: "#FAFAFA",
        surface: "#FFFFFF",
        subtle: "#F4F4F5",
        line: { DEFAULT: "#E4E4E7", strong: "#8E8E97" },
        ink: { DEFAULT: "#18181B", secondary: "#52525B", muted: "#71717A" },
        accent: { DEFAULT: "#4F46E5", hover: "#4338CA", soft: "#EEF2FF", line: "#C7D2FE" },
        success: { DEFAULT: "#15803D", soft: "#F0FDF4", line: "#BBF7D0" },
        warning: { DEFAULT: "#B45309", soft: "#FFFBEB", line: "#FDE68A" },
        danger: { DEFAULT: "#B91C1C", hover: "#991B1B", soft: "#FEF2F2", line: "#FECACA" },
        info: { DEFAULT: "#1D4ED8", soft: "#EFF6FF", line: "#BFDBFE" },
        orange: { DEFAULT: "#C2410C", soft: "#FFF7ED", line: "#FED7AA" },
      },
      fontFamily: {
        sans: ["var(--font-inter)", "ui-sans-serif", "system-ui", "sans-serif"],
        mono: ["ui-monospace", "SFMono-Regular", "Menlo", "Consolas", "monospace"],
      },
      borderRadius: { md: "6px", lg: "8px", xl: "12px" },
      boxShadow: { overlay: "0 8px 24px -4px rgb(24 24 27 / 0.12), 0 2px 6px -2px rgb(24 24 27 / 0.08)" },
      transitionDuration: { DEFAULT: "150ms" },
    },
  },
  plugins: [],
};

export default config;
