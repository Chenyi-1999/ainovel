// Browser clipboard permission varies between webviews. Always leave the
// calling screen in control of the visible, selectable final fallback.
export async function copyToClipboard(text: string, valid: () => boolean = () => true) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    if (!valid()) return false;
    const before = document.activeElement;
    const area = document.createElement("textarea");
    area.value = text;
    area.readOnly = true;
    area.style.position = "fixed";
    area.style.opacity = "0";
    area.style.pointerEvents = "none";
    document.body.appendChild(area);
    try {
      area.focus({ preventScroll: true });
      area.select();
      return document.execCommand("copy");
    } catch {
      return false;
    } finally {
      area.remove();
      if (before instanceof HTMLElement && before.isConnected) before.focus({ preventScroll: true });
    }
  }
}
