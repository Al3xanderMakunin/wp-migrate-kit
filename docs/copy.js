const copyButton = document.querySelector('#copy');
const launchCommand = document.querySelector('#launch');
const copyStatus = document.querySelector('#copy-status');

if (navigator.clipboard?.writeText) {
  copyButton.hidden = false;
  copyButton.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(launchCommand.textContent);
      copyStatus.textContent = 'Команда скопирована.';
    } catch {
      copyStatus.textContent = 'Выделите команду и скопируйте её вручную.';
    }
  });
}
