const mobile = matchMedia('(max-width: 42rem)');
const menu = document.querySelector('.menu');

function setMenuLayout() {
  menu.open = !mobile.matches;
}
setMenuLayout();
mobile.addEventListener('change', setMenuLayout);

const outline = document.querySelector('.outline');
const headings = document.querySelectorAll('.prose h2[id], .prose h3[id]');
for (const heading of headings) {
  const item = document.createElement('li');
  const link = document.createElement('a');
  if (heading.tagName === 'H3') item.classList.add('subsection');
  link.href = '#' + encodeURIComponent(heading.id);
  link.textContent = heading.textContent;
  item.append(link);
  outline.querySelector('ul').append(item);
}
outline.hidden = headings.length === 0;

for (const block of document.querySelectorAll('.prose pre, .prose table')) {
  if (block.scrollWidth > block.clientWidth) block.tabIndex = 0;
}
