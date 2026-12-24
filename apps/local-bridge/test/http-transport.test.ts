import assert from "node:assert/strict";
import test from "node:test";
import { HttpBridgeTransport } from "../src/http-transport.ts";

test("HTTP transport uses bearer auth and the server's heartbeat/event/task endpoints", async () => {
  const requests: Array<{ url: string; init: RequestInit }> = [];
  const fetcher: typeof fetch = async (input, init = {}) => {
    const url = String(input);
    requests.push({ url, init });
    if (url.endsWith("/heartbeat")) {
      return new Response(JSON.stringify({ status: "connected" }), { status: 200 });
    }
    if (url.endsWith("/events")) {
      const body = JSON.parse(String(init.body));
      return new Response(
        JSON.stringify({ eventId: body.eventId, cursor: "p:1", sequence: 1, duplicate: false }),
        { status: 200 },
      );
    }
    return new Response(JSON.stringify([]), { status: 200 });
  };
  const transport = new HttpBridgeTransport(
    "https://agentboard.example/api/v1",
    "bridge-1",
    "ab_secret",
    fetcher,
  );
  const ready = await transport.connect(
    {
      type: "bridge.hello",
      protocolVersion: 1,
      bridgeId: "bridge-1",
      projectId: "project-1",
      lastAcknowledgedCursor: null,
    },
    "ab_secret",
  );
  assert.equal(ready.projectId, "project-1");
  const ack = await transport.append({
    type: "activity.append",
    event: {
      eventId: "event-1",
      projectId: "project-1",
      taskId: null,
      eventType: "repository.change",
      occurredAt: "2026-12-24T00:00:00.000Z",
      payload: { paths: ["src/file.ts"] },
    },
  });
  assert.equal(ack.cursor, "p:1");
  await transport.taskOffers();
  assert.equal(requests.length, 3);
  assert.equal(requests[0].url, "https://agentboard.example/api/v1/bridges/bridge-1/heartbeat");
  assert.equal(requests[0].init.headers && (requests[0].init.headers as Record<string, string>).Authorization,
    "Bearer ab_secret");
  assert.equal(requests[2].url, "https://agentboard.example/api/v1/bridges/bridge-1/tasks");
});

test("HTTP transport rejects non-HTTPS remote API URLs", () => {
  assert.throws(
    () => new HttpBridgeTransport("http://agentboard.example/api/v1", "bridge-1", "secret"),
    /HTTPS/,
  );
});
