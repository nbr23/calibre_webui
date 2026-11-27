const shelf = document.getElementById('books_list');
const searchForm = document.querySelector('.library-search');
const loadMore = document.getElementById('load_more');
const shelfMessage = document.getElementById('shelf-message');

function searchLink(name, scope) {
  const url = new URL(searchForm.action);
  url.searchParams.set('search', name);
  url.searchParams.set('search_scope', scope);
  return url;
}

function bookCard(book) {
  const card = document.getElementById('book-card').content.cloneNode(true);
  const editUrl = shelf.dataset.editUrl.replace('/0/', '/' + book.id + '/');
  const coverLink = card.querySelector('.book-cover-container');
  coverLink.href = editUrl;
  coverLink.setAttribute('aria-label', book.title);
  card.querySelector('.cover').src = shelf.dataset.thumbUrl.replace('/0/', '/' + book.id + '/');
  const badge = card.querySelector('.read-banner');
  badge.textContent = book.dnf ? 'DNF' : book.read ? 'Read' : '';
  badge.classList.toggle('dnf', Boolean(book.dnf));
  badge.hidden = !badge.textContent;

  const title = card.querySelector('.book-title');
  title.href = editUrl;
  title.textContent = book.title;
  const series = card.querySelector('.book-series');
  if (book.series) {
    series.href = searchLink(book.series, 'series');
    series.textContent = '#' + book.series_index;
    series.setAttribute('aria-label', book.series + ' ' + series.textContent);
  } else {
    series.remove();
  }
  const authors = card.querySelector('.book-authors');
  for (const name of (book.authors || '').split(';').filter(Boolean)) {
    if (authors.childNodes.length) authors.append(' · ');
    const link = document.createElement('a');
    link.href = searchLink(name, 'authors');
    link.textContent = name;
    authors.append(link);
  }
  return card;
}

let page;
let limit;
let activeRequest;

function showShelfMessage(message) {
  shelfMessage.textContent = message;
  shelfMessage.hidden = !message;
}

async function loadBooks() {
  if (activeRequest || loadMore.hidden) return;
  const controller = new AbortController();
  activeRequest = controller;
  loadMore.disabled = true;
  const url = new URL(shelf.dataset.url, location.href);
  const filters = new URLSearchParams(location.search);
  for (const key of ['search', 'search_scope', 'read_status']) {
    if (filters.has(key)) url.searchParams.set(key, filters.get(key));
  }
  url.searchParams.set('page', page);
  url.searchParams.set('limit', limit);
  try {
    const response = await fetch(url, {signal: controller.signal});
    if (!response.ok) throw new Error(response.statusText);
    const books = await response.json();
    if (activeRequest !== controller) return;
    if (page === 1) shelf.replaceChildren();
    const fragment = document.createDocumentFragment();
    for (const book of books) fragment.append(bookCard(book));
    shelf.append(fragment);
    showShelfMessage(page === 1 && !books.length ? 'No books found!' : '');
    loadMore.hidden = books.length < limit;
    page += 1;
  } catch (error) {
    if (activeRequest !== controller) return;
    if (page === 1) shelf.replaceChildren();
    showShelfMessage('Could not load books. Use Load more to retry.');
  } finally {
    if (activeRequest === controller) {
      activeRequest = null;
      loadMore.disabled = false;
    }
  }
}

function refreshShelf() {
  if (activeRequest) activeRequest.abort();
  activeRequest = null;
  page = 1;
  const columns = getComputedStyle(shelf).gridTemplateColumns.split(' ').length;
  limit = Math.min(120, Math.max(12, columns * 3));
  const placeholder = document.getElementById('shelf-placeholder');
  shelf.replaceChildren();
  for (let i = 0; i < columns * 3; i++) shelf.append(placeholder.content.cloneNode(true));
  showShelfMessage('');
  loadMore.hidden = false;
  loadBooks();
}

loadMore.addEventListener('click', loadBooks);
window.addEventListener('scroll', () => {
  if (shelfMessage.hidden && window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 1) {
    loadBooks();
  }
}, {passive: true});
document.addEventListener('tasks-finished', refreshShelf);
refreshShelf();
