# Go-to-market: provenance-miner Cloud

Internal document. Not for publication. The pricing page copy in section 4 is
the only part written for customers.

---

## 1. Positioning

**One sentence:** Every extraction tool shows you what it kept. We show you what
we threw away and why, so you can audit the output instead of trusting it.

**The category we are creating:** auditable evidence extraction. Not "AI
research assistant" (crowded, undifferentiated, sells to nobody with a budget),
not "RAG" (a technique, not a product), not "data enrichment" (implies we invent
fields).

**The insight the product is built on:** an LLM pipeline is unfalsifiable by
default. You cannot tell whether a missing fact was never found or was found and
silently dropped. That is fine for a demo and fatal for a model, a compliance
review, or an agent that has to justify itself. The rejection log is the fix, and
it is the thing competitors cannot copy without rebuilding their pipeline.

**Why now:** agents are being deployed into workflows where a wrong fact has a
cost. "The model said so" stopped being an acceptable answer about eighteen
months ago. The market for grounding with citations exists; the market for
grounding with *auditable rejection* does not have a vendor yet.

---

## 2. Who we sell to, and the actual trigger

| Segment | The trigger that makes them look | What they say | What we say back |
| --- | --- | --- | --- |
| Quant / research desks | A model traded on a fact that turned out to be stale or misattributed | "We need dated, sourced facts" | "Every fact carries its observation time and a chain back to the bytes" |
| AI agent builders | An agent confidently cited something that did not exist | "We need grounding" | "You get the rejection log too, so you can show the agent considered and discarded" |
| Compliance / risk | An auditor asked "how do you know this is true" | "We need provenance" | "Immutable provenance chain plus a calibration history showing your confidence was honest" |

**The best first customer** is the second row. Agent builders feel the pain
weekly, buy with a credit card, and do not need a security review. Land there,
expand into the first row.

**Disqualify fast:** anyone who wants us to crawl the web for them, anyone who
wants a truth oracle, anyone whose evaluation is "does it find more facts"
rather than "can I defend the facts it found". We lose those deals on purpose.

---

## 3. The three objections, and the honest answers

**"Why not just use an LLM with a citation prompt?"**
Because a citation prompt tells you what the model kept. It does not tell you
what it discarded, it cannot tell you a fact was already known, and it has no
notion of staleness. Run both on the same 500 candidates and diff the rejection
logs. Ours has one; theirs does not exist.

**"How do I know your confidence numbers mean anything?"**
You do not, until you calibrate. That is why `provminer calibrate` exists and why
the dashboard shows your hit rate per confidence band with a Brier score. We are
the only vendor that will tell you which of our own confidence bands to
distrust. On the demo data it flags 0.9–1.0 as holding up 0% of the time.

**"What if your source is wrong?"**
Then a well-sourced wrong claim passes. We check provenance and novelty, not
truth. We say this on the pricing page. It costs us a few deals with people who
wanted a truth oracle and buys us credibility with everyone who understands the
problem.

---

## 4. Pricing page copy

> ### Auditable evidence extraction
>
> Point us at candidate claims. We return the ones that survive five gates, each
> with a provenance chain back to its source — and a rejection log explaining
> every claim we dropped and why.
>
> Most tools show you what they kept. That is unfalsifiable. We show both sides,
> so you can audit the reasoning instead of trusting the output.
>
> **[ Start free ]** — 5,000 claims/month, no card
>
> ---
>
> **Free — $0**
> 5,000 claims/month · 100 runs · 10 req/min · community support
>
> **Starter — $49/month**
> 100,000 claims/month · 1,000 runs · 60 req/min · email support · webhooks
> *$0.40 per additional 1,000 claims*
>
> **Pro — $299/month**
> 1,000,000 claims/month · 10,000 runs · 300 req/min · priority support ·
> live URL fetching · calibration history
> *$0.25 per additional 1,000 claims*
>
> **Enterprise — talk to us**
> Custom volume · SSO · dedicated region · audit exports · SLA
>
> ---
>
> **What we do not do:** we are not a search engine, we do not crawl the web for
> you, and we do not check whether a source is correct. We check provenance and
> novelty. A well-sourced wrong claim will pass — that is your model's problem to
> solve, and we will not pretend otherwise.

The last paragraph is a feature. It filters out the customers who would churn
after one month because we did not read their minds.

---

## 5. Launch checklist

**Before launch**
- [ ] Quickstart that works in under five minutes, tested on a clean machine
- [ ] OpenAPI docs published at a public URL
- [ ] Three worked examples with real output: an RSS feed, a URL list, a JSON file
- [ ] The demo report hosted and linked from the landing page
- [ ] Status page
- [ ] Support inbox with a stated response time we can actually hit
- [ ] Pricing page with the copy above
- [ ] Terms and privacy policy (GDPR delete endpoint must exist before we claim it)

**Launch day**
- [ ] Show HN: "Show HN: Evidence extraction with a rejection log" — lead with
      the rejection log, not the pipeline
- [ ] Post the demo report as the artifact, not a screenshot
- [ ] r/MachineLearning and r/LocalLLaMA — frame as grounding, not as a product
- [ ] One technical post: "Why your extraction pipeline is unfalsifiable"
- [ ] Email the ten agent builders already in the network

**The one metric that matters in month one:** how many signups run a second
mine. A first run is curiosity. A second run means the rejection log showed them
something they could not get elsewhere.

---

## 6. What would make me kill this

Write these down now so the decision is not made emotionally in month nine.

- Fewer than 20% of free signups run a second mine. The rejection log is not
  the wedge we think it is.
- Nobody converts to paid by month three. The pain is real but not budgeted.
- Every deal stalls on "we already do this with a prompt". The differentiation
  is not legible to buyers, which is a marketing failure, not a product one —
  fix the message before the product.
- A well-funded competitor ships an audit trail. Then we compete on calibration
  and on being the one that will tell you your confidence is wrong.

---

## 7. Naming

`provenance-miner` is a good library name and a bad product name. It describes
the mechanism, not the outcome, and "miner" reads as crypto to half the people
who see it.

Candidates, in order of preference:

1. **Ledger** — the audit trail is the product. Short, serious, no crypto smell.
2. **Attest** — the act of vouching for a fact with evidence.
3. **Provenance** — plain, but likely contested as a trademark.
4. **Reject** — bold, memorable, states the differentiator. Risky.

Keep `provenance-miner` as the open-source library name regardless. The library
is the top of the funnel; the product is what people pay for.
