/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        hud: {
          bg: '#282c34',
          elev: '#1e222a',
          card: '#20242c',
          border: '#355a66',
          text: '#c8d8e4',
          dim: '#7c93a0',
          accent: '#e06c75',
          ok: '#50fa7b',
          warn: '#f0ad4e',
          danger: '#ff4444',
        },
      },
      fontFamily: {
        mono: ['"Fira Code"', '"JetBrains Mono"', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'Consolas', 'monospace'],
      },
    },
  },
  plugins: [],
};
