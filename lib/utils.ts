/** Dependency-free class joining. Use your shadcn cn helper when merging
 * conflicting Tailwind utilities; this helper deliberately does not resolve them. */
export function cn(...values: Array<string | false | null | undefined>): string {
  return values.filter(Boolean).join(" ");
}
