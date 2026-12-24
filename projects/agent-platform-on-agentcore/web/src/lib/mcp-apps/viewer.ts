import type { AppBridge, PostMessageTransport } from "@modelcontextprotocol/ext-apps/app-bridge";

let sandboxOriginPromise: Promise<string> | null = null;

async function readSandboxOrigin(): Promise<string> {
  const response = await fetch("/client-config", { cache: "no-store" });
  if (!response.ok) throw new Error(`샌드박스 설정을 불러오지 못했습니다 (HTTP ${response.status}).`);
  const { sandboxOrigin } = await response.json();
  const page = window.location;
  const local = page.hostname === "localhost" || page.hostname === "127.0.0.1" || page.hostname.endsWith(".local");
  const origin = sandboxOrigin || (local && ["3000", "8000", "3001", "8001"].includes(page.port) ? "http://localhost:3001" : "");
  if (!origin) throw new Error("샌드박스 출처가 설정되지 않았습니다. SANDBOX_ORIGIN을 확인하세요.");
  const url = new URL(origin);
  if (!["http:", "https:"].includes(url.protocol) || url.origin === page.origin) {
    throw new Error("앱의 샌드박스에는 플랫폼과 다른 HTTP(S) 출처가 필요합니다.");
  }
  return url.origin;
}

/** Concurrent viewers share a request. A failed read can be retried in this tab. */
export function fetchRuntimeSandboxOrigin(): Promise<string> {
  sandboxOriginPromise ??= readSandboxOrigin().catch((error) => {
    sandboxOriginPromise = null;
    throw error;
  });
  return sandboxOriginPromise;
}

export async function closeViewerTransport(
  bridge: Pick<AppBridge, "teardownResource">,
  transport: Pick<PostMessageTransport, "onmessage" | "close">,
): Promise<void> {
  // While waiting for the acknowledgement, this detached viewer may only
  // return responses. New requests belong to the mounted viewer.
  const receive = transport.onmessage;
  transport.onmessage = (message, extra) => {
    if (!("method" in message)) receive?.(message, extra);
  };
  try {
    await bridge.teardownResource({}, { timeout: 1000 });
  } catch {
    // The frame may already have been removed during React cleanup.
  } finally {
    await transport.close();
  }
}
