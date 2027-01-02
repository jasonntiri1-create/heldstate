# Watchkeeper x402 receipt comparison (read-only preview)

This example compares two existing public MultiversX **devnet** receipts with
Heldstate's public [Verified Action Ledger](action-ledger.md) and
[retry protection contract](retry-guard.md). It is not a live payment integration,
a guarantee of settlement, or an endorsement of the external prototype.
No credentials, payment requests, refunds, RPC writes, private runtime, or
persistent ledger are involved.

## Run

From the public checkout with Python 3.10+:

```powershell
python -m pip install cryptography
$env:PYTHONPATH = (Resolve-Path src).Path
python examples/watchkeeper_x402.py
```

The optional cryptography dependency is for this example only; Heldstate's
package dependencies are unchanged. If the endpoint cannot be fetched by
Python, use copies of the two published public JSON receipts, named as below;
no redirects or automatic key changes are followed by the example.

```powershell
$dir = Join-Path $env:TEMP ("watchkeeper-receipts-" + [guid]::NewGuid())
New-Item -ItemType Directory $dir | Out-Null
foreach ($id in @("lat-final-1798885184593-0", "live-refund-1798883852744")) {
    Invoke-WebRequest -Uri "https://watchkeeperapp.io/x402/receipt/$id" -TimeoutSec 15 -MaximumRedirection 0 -OutFile (Join-Path $dir "$id.json")
}
python examples/watchkeeper_x402.py --receipts-dir $dir
```

Public sources: [receipt schema](https://watchkeeperapp.io/x402/schema/receipt.json),
[published Ed25519 keys](https://watchkeeperapp.io/.well-known/x402-keys.json),
[verifier](https://watchkeeperapp.io/x402/verify-receipt.mjs), and
[discussion](https://github.com/multiversx/mx-x402/issues/1#issuecomment-8309426938).
Only the two named fixture requests are accepted by the network reader; the
published devnet public key and expected fixture identity are pinned as observed
on 2027-01-02. Re-evaluate them through trusted channels before accepting rotation.
The example restricts canonical JSON to the shared ASCII/safe-integer subset;
other values fail closed rather than guessing encoding rules. It implements
verification with PyCA cryptography, not execution of a downloaded script.

## Observed results (2027-01-02)

| Public devnet receipt | Ed25519 | Source payment assertion | Source delivery assertion | Separate refund assertion |
| --- | --- | --- | --- | --- |
| lat-final-1798885184593-0 | VERIFIED | PAID | DELIVERED | UNKNOWN |
| live-refund-1798883852744 | VERIFIED | PAID | UNKNOWN | REFUNDED |

Both signatures verified against the pinned public key. Both JSON documents
matched the recorded fixture identity: network, request ID, provider fingerprint,
wallet, provider, amount and asset. Both outputs reported zero local invocations,
zero external writes and no retry authorization. A negative delivery flag is
not definitive proof of non-execution. Refund confirmation is not delivery.

The signed assertions are a **separate lane**. Neither receipt supplies a
monotonic source revision; the demo also has no persisted pre-dispatch mapping,
recorded invocation or independent chain confirmation. The local ledger
therefore stays UNKNOWN and no business proof is appended. Fabricating a
source revision or local invocation just to obtain a positive ledger result
would violate the public contract. This is the interoperability boundary
the example makes explicit, not a failing test.

For future ingestion, the host needs independently established operation/intent
mapping (not treating provider and Heldstate fingerprints as interchangeable),
trusted provider and key identity, source ordering (e.g. signed monotonic
revision with equal-revision conflict handling), and authoritative settlement
and delivery evidence correlated to real operations. Keep refunds in a
separate record; the public ledger does not have a refund axis. No changes to
Heldstate's existing APIs or ledger schema are proposed here.

Offline unit checks (optional crypto dependency):

```powershell
python -m pytest -q tests/test_watchkeeper_x402.py
```
