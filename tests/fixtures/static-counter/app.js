let count = 0;
document.getElementById('inc').onclick = () => {
  count += 1;
  document.getElementById('count').textContent = String(count);
};
