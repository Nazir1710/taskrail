// Dark is the default; only a saved choice of the light theme changes it.
try {
  if (localStorage.getItem('taskrail.theme') === 'light') {
    document.documentElement.classList.remove('dark')
  }
} catch {
  // Storage can be blocked. The default theme still applies.
}
