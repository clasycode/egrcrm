(() => {
  const board = document.querySelector('[data-outreach-board]');
  const dialog = document.getElementById('outreach-dialog');
  if (!board || !dialog) return;
  const content = dialog.querySelector('[data-outreach-dialog-content]');
  let dragged;
  let opener;
  const scrollKey = 'crm-outreach-board-scroll';
  try {
    const saved = JSON.parse(sessionStorage.getItem(scrollKey));
    if (saved?.url === location.href) {
      sessionStorage.removeItem(scrollKey);
      requestAnimationFrame(() => {
        board.scrollLeft = saved.left;
        window.scrollTo({top: saved.top, behavior: 'instant'});
      });
    }
  } catch (_) {}

  function showCard(card, trigger) {
    opener = trigger;
    content.replaceChildren(card.querySelector('template').content.cloneNode(true));
    dialog.showModal();
  }

  function showDate() {
    const stage = content.querySelector('[data-outreach-stage]');
    content.querySelector('[data-board-date]').hidden = stage.value !== 'later';
  }

  function endDrag() {
    dragged?.classList.remove('is-dragging');
    dragged = null;
    board.querySelectorAll('.is-drop-target').forEach(column => column.classList.remove('is-drop-target'));
  }

  board.addEventListener('click', event => {
    const trigger = event.target.closest('[data-outreach-open]');
    if (!trigger) return;
    showCard(trigger.closest('[data-outreach-card]'), trigger);
    if (trigger.hasAttribute('data-outreach-tasks')) {
      content.querySelector('[data-board-task-details]')?.scrollIntoView({block: 'nearest'});
    }
  });

  content.addEventListener('change', event => {
    if (event.target.matches('[data-outreach-stage]')) showDate();
  });
  content.addEventListener('submit', () => {
    try {
      sessionStorage.setItem(scrollKey, JSON.stringify({
        url: location.href, top: window.scrollY, left: board.scrollLeft,
      }));
    } catch (_) {}
  });
  dialog.querySelector('[data-outreach-close]').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => opener?.focus({preventScroll: true}));

  board.addEventListener('dragstart', event => {
    const card = event.target.closest('[data-outreach-card]');
    if (!card || event.target.closest('a, input, select')) return;
    dragged = card;
    card.classList.add('is-dragging');
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData('text/plain', card.querySelector('h3').textContent.trim());
  });
  board.addEventListener('dragend', endDrag);
  board.addEventListener('dragover', event => {
    const column = event.target.closest('[data-column]');
    if (!dragged || !column || column === dragged.closest('[data-column]')) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'move';
    board.querySelectorAll('[data-column]').forEach(item => item.classList.toggle('is-drop-target', item === column));
  });
  board.addEventListener('dragleave', event => {
    const column = event.target.closest('[data-column]');
    if (column && !column.contains(event.relatedTarget)) column.classList.remove('is-drop-target');
  });
  board.addEventListener('drop', event => {
    const column = event.target.closest('[data-column]');
    if (!dragged || !column || column === dragged.closest('[data-column]')) return;
    event.preventDefault();
    const card = dragged;
    endDrag();
    showCard(card, card.querySelector('[data-outreach-open]'));
    content.querySelector('[data-outreach-stage]').value = column.dataset.column;
    showDate();
    if (column.dataset.column === 'later') {
      content.querySelector('[name=follow_up_on]').focus();
    } else {
      const button = content.querySelector('[value=board_move]');
      button.form.requestSubmit(button);
    }
  });
})();
