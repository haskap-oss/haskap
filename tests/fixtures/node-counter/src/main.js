import { next } from "./counter.js";

let count = 0;
document.getElementById("inc").onclick = () => {
  count = next(count);
  document.getElementById("count").textContent = String(count);
};
