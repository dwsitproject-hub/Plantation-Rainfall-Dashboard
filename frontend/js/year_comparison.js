function setupYearComparison(selectedYears, render) {
  const yearMenu = $('#yearComparison');
  const yearOptions = $('#yearOptions');
  function updateYears() {
    selectedYears.clear();
    yearOptions.querySelectorAll('input:checked').forEach(box => selectedYears.add(Number(box.value)));
    $('#yearCount').textContent = selectedYears.size ? selectedYears.size + ' selected' : 'None selected';
    $('#clearYears').disabled = !selectedYears.size;
    render();
  }
  yearOptions.onchange = updateYears;
  $('#clearYears').onclick = () => {
    yearOptions.querySelectorAll('input:checked').forEach(box => { box.checked = false; });
    updateYears();
    yearMenu.querySelector('summary').focus();
  };
  document.addEventListener('click', event => {
    if (!yearMenu.contains(event.target)) yearMenu.open = false;
  });
  yearMenu.addEventListener('keydown', event => {
    if (event.key === 'Escape') {
      yearMenu.open = false;
      yearMenu.querySelector('summary').focus();
    }
  });
  return function setAvailableYears(years) {
    for (const year of selectedYears) {
      if (!years.includes(year)) selectedYears.delete(year);
    }
    yearOptions.replaceChildren();
    for (const year of [...years].sort((a, b) => b - a)) {
      const label = document.createElement('label');
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.value = year;
      box.checked = selectedYears.has(year);
      label.append(box, document.createTextNode(year));
      yearOptions.append(label);
    }
    $('#yearCount').textContent = selectedYears.size ? selectedYears.size + ' selected' : 'None selected';
    $('#clearYears').disabled = !selectedYears.size;
  };
}
