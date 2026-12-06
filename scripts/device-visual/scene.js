/* 只由隔离场景服务器加载。使用正式渲染器，不创建真实会话。 */
window.addEventListener('load', async () => {
  await new Promise(resolve => setTimeout(resolve, 500));
  const selector = document.querySelector('#letterStyle');
  selector.value = 'paper';
  selector.dispatchEvent(new Event('change'));
});
