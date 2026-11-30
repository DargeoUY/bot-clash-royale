const activity = document.getElementById("session-activity");
if (activity) {
  let last = 0;
  let deadline;
  const expire = () => window.location.replace(activity.dataset.login);
  const reset = () => {
    clearTimeout(deadline);
    deadline = setTimeout(expire, 300000);
  };
  async function notify(event) {
    if (!event.isTrusted || Date.now() - last < 15000) return;
    last = Date.now();
    try {
      const response = await fetch(activity.dataset.endpoint, {
        method: "POST", keepalive: true, body: new URLSearchParams({csrf: activity.dataset.csrf})
      });
      if (response.status === 204) reset();
      else if (response.status === 401 || response.status === 403) expire();
    } catch (_) {
      // The server still enforces expiry while disconnected.
    }
  }
  for (const event of ["pointerdown", "keydown", "wheel", "touchstart"]) {
    document.addEventListener(event, notify, {passive: true});
  }
  reset();
}
