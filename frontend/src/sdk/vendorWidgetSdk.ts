/** Lightweight JS Widget SDK for BormoSklad Vendor API 1.0 iframe widgets. */
export interface WidgetContextMessage {
  name: "Open" | "Save" | "Change";
  extensionPoint: string;
  objectId?: string;
}

export function initVendorWidget(
  onContext: (msg: WidgetContextMessage) => void,
): () => void {
  const handler = (event: MessageEvent<WidgetContextMessage>) => {
    if (event.data && typeof event.data.name === "string") {
      onContext(event.data);
    }
  };
  window.addEventListener("message", handler);
  window.parent.postMessage({ name: "WidgetReady" }, "*");
  return () => window.removeEventListener("message", handler);
}
