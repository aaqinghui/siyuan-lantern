import assert from "node:assert/strict";
import { createServer } from "node:http";
import { once } from "node:events";
import { randomUUID } from "node:crypto";

// A loopback-only test relay with one intentionally lost successful response.
// It never logs a request body, header, address or secret.
export async function lostReply(client, base, material) {
  let drop = true,
    commits = 0;
  const relay = createServer(async (req, res) => {
    const chunks = [];
    for await (const part of req) chunks.push(part);
    const body = Buffer.concat(chunks);
    const action = JSON.parse(body).Action;
    const reply = await fetch(base + "api/v1/device/action", {
      method: "POST",
      headers: {
        "X-Device": req.headers["x-device"],
        "X-Proof": req.headers["x-proof"],
        "X-Lantern": "1",
        "X-Lantern-Contract": req.headers["x-lantern-contract"],
        "Content-Type": "application/json",
      },
      redirect: "error",
      body,
    });
    const result = await reply.arrayBuffer();
    if (action === "commit") {
      commits++;
      if (drop && reply.ok) {
        drop = false;
        res.destroy();
        return;
      }
    }
    res.writeHead(reply.status, { "Content-Type": "application/json" });
    res.end(Buffer.from(result));
  });
  relay.listen(0, "127.0.0.1");
  await once(relay, "listening");
  try {
    client.base = "http://127.0.0.1:" + relay.address().port + "/";
    const ID = randomUUID();
    const r = await client.stage(
      {
        Target: "new",
        Kind: "book",
        Root: "book",
        Single: true,
        Duration: 3600000,
      },
      [material],
      ID,
    );
    await assert.rejects(
      client.call({ Action: "commit", ID, Confirm: r.Confirm }),
    );
    assert(client.uncertain.has(ID));
    await client.reconcile();
    assert(!client.uncertain.has(ID));
    assert.equal(client.record.get(ID).State, "done");
    const before = await client.call({ Action: "query", ID }),
      after = await client.call({ Action: "query", ID });
    assert.equal(commits, 1);
    assert.equal(before.Deadline, after.Deadline);
    assert.equal(before.URL, after.URL);
    assert.equal((await fetch(before.URL)).status, 200);
    console.log(
      "PASS loopback disconnect after committed write, original ID reconciled without reissuing",
    );
    return before;
  } finally {
    client.base = base;
    relay.closeAllConnections();
    relay.close();
  }
}
