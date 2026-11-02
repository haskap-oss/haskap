# Optional React Aurora component

Haskap's actual browser application uses the functional vanilla module `harness/ui/page/ambient_background.js`. These files are a portable React 19 counterpart for React clients. They do not migrate Haskap to React, install a framework, change its startup, or alter its offline Content Security Policy.

Copy `aurora.tsx`, `aurora.css`, `aurora-utils/use-in-view.ts` into your React client's `src/components/ui`, and the small `lib/utils.ts` helper into `src/lib` (or retain your existing shadcn `cn`). The component imports its CSS and only depends on React. It needs no icons, imagery, network request, or CDN. Choose a sufficiently contrasting content background and keep the effect intensity low behind text.

```tsx
import { Aurora } from "@/components/ui/aurora";

export function Welcome() {
  return (
    <Aurora colors={["#6f8f82", "#72709c", "#8296b5"]}
      duration={24} intensity={0.25} className="rounded-2xl p-8">
      <h1>What shall we make?</h1>
    </Aurora>
  );
}
```

`duration` is seconds (1–300); `intensity` is opacity (0–1). The component accepts standard div props, children, styles and a React 19 `ref`, preserving callback-ref cleanup. Three radial gradients move through transforms. An IntersectionObserver pauses the motion outside the viewport and disconnects on cleanup. Reduced motion stops animation; reduced transparency and forced colors hide decoration.

For a **separate new React client**, use the current [shadcn Vite setup](https://ui.shadcn.com/docs/installation/vite), including its React/TypeScript template and alias configuration. Set `@/*` to `./src/*` in TypeScript paths and map `@` to `src` in your bundler. These settings belong in that client, not Haskap's Python application. See [TypeScript JSX configuration](https://www.typescriptlang.org/docs/handbook/jsx.html) for `react-jsx`.

Tailwind is optional for this component's effect. If your client uses Tailwind 4, follow the official [Vite installation](https://tailwindcss.com/docs/installation/using-vite), enable its Vite plugin and put `@import "tailwindcss";` in your global stylesheet. The local `aurora.css` supplies the animation, so no Tailwind animation plugin or configuration file is required. Standard shadcn projects can retain their own `cn` dependency setup. [React's ref documentation](https://react.dev/reference/react-dom/components/common#ref-callback) covers React 19 callback cleanup.
