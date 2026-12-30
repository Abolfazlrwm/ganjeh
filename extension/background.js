chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true });

chrome.runtime.onStartup.addListener(async () => {
  const { origins } = await chrome.permissions.getAll();
  if (origins?.length) await chrome.permissions.remove({ origins });
});
