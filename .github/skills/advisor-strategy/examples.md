# Advisor Strategy — Usage Examples

> 6 real-world examples covering all domain advisors and multi-advisor consultations.

## Example 1: Architecture Advisor (Autonomous Trigger)

**Scenario:** User asks to add a caching layer to an API. Multiple caching strategies are viable.

**Executor behavior:**

```
User: "Add caching to our product API endpoints"

Executor thinks: Multiple valid approaches (Redis, in-memory, CDN, HTTP cache headers).
This is an architectural decision with trade-offs. → Trigger Architecture Advisor.

Executor says:
"I'm consulting the **Architecture Advisor** (Claude Opus 4.6) on the best caching strategy
for your product API endpoints."

Executor dispatches:
Agent(
  description: "Architecture advisor on caching",
  model: "opus",
  prompt: """
  You are a senior software architect advisor. Another AI agent is consulting you
  on an architectural decision.

  ## System Context
  Express.js API with PostgreSQL database serving product data. ~10k requests/min.
  Currently no caching layer. Response times averaging 200ms.

  ## Design Question
  What caching strategy should we implement for product API endpoints?

  ## Current State
  [reads and includes relevant route files, DB queries, and config]

  ## Constraints
  - Must reduce p95 latency to under 50ms
  - Products update ~100 times/day
  - Team is small, operational complexity matters
  - Already have Redis in the stack for sessions

  ## Options Being Considered
  1. Redis cache with TTL
  2. In-memory cache (node-cache)
  3. HTTP cache headers + CDN
  4. Hybrid: in-memory L1 + Redis L2

  ## Instructions
  [Architecture advisor template]
  """
)

Executor presents:
---
**Advisor Response** (Architecture · Claude Opus 4.6)

1. **Analysis:** Given 10k req/min and Redis already in-stack, Redis cache with
   smart invalidation is the clear winner. In-memory alone risks inconsistency
   across instances. CDN alone doesn't help authenticated endpoints...

2. **Recommended approach:** Redis cache with event-driven invalidation...

3. **Key interfaces:** [cache middleware code]

4. **Migration strategy:** Start with read-through cache on /products/:id...

5. **Watch out for:** Cache stampede on cold start, stale reads during...
---

Based on the advisor's analysis, I'll implement Redis caching with event-driven
invalidation. This leverages your existing Redis setup and gives us consistent
caching across instances. Let me start with the cache middleware.
```

## Example 2: Debugging Advisor (After 2 Failed Attempts)

**Scenario:** Test is failing intermittently. Executor tried two fixes that didn't work.

```
Executor thinks: I've tried fixing the race condition in the queue processor
and adding a mutex, but the test still fails ~30% of the time. I'm stuck.
→ Trigger Debugging Advisor.

Executor says:
"I've tried two approaches to fix this flaky test and neither worked. Let me
consult the **Debugging Advisor** (Claude Opus 4.6) for root cause analysis."

Executor dispatches:
Agent(
  description: "Debugging advisor on flaky test",
  model: "opus",
  prompt: """
  You are a senior debugging specialist advisor...

  ## Symptom
  test/queue.test.ts "should process items in order" fails ~30% of the time.
  Error: Expected [1,2,3] but received [1,3,2].

  ## What Has Been Tried
  1. Added mutex around queue.push() — still fails
  2. Added await to the async processor callback — still fails

  ## Relevant Code
  [reads and includes queue.ts, queue.test.ts]

  ## Environment
  Node.js 20, vitest, macOS

  ## Instructions
  [Debugging advisor template]
  """
)
```

## Example 3: Security Advisor (Explicit Trigger)

```
User: "Security review the new auth middleware before we ship"

Executor says:
"Running a **Security Advisor** (Claude Opus 4.6) review on the auth middleware."

Executor dispatches:
Agent(
  description: "Security advisor on auth middleware",
  model: "opus",
  prompt: """
  You are a senior security engineer advisor...

  ## Component Under Review
  Express middleware handling JWT authentication and role-based access control.

  ## Code
  [reads and includes auth.middleware.ts, rbac.ts, jwt.utils.ts with file paths]

  ## Known Threat Model
  - Auth bypass via token manipulation
  - Privilege escalation between roles
  - Token theft/replay
  - Timing attacks on comparison

  ## Specific Concerns
  The executor noticed the JWT verification doesn't check the `iss` claim.

  ## Instructions
  [Security advisor template]
  """
)
```

## Example 4: Multi-Advisor Consultation

**Scenario:** User wants to add real-time notifications. This spans architecture, security, and performance.

```
Executor says:
"This touches architecture, security, and performance. I'm consulting three
domain advisors in parallel."

Executor dispatches THREE Agent calls in ONE message:

Agent(description: "Architecture advisor on notifications", model: "opus", ...)
Agent(description: "Security advisor on WebSocket auth", model: "opus", ...)
Agent(description: "Performance advisor on notification throughput", model: "opus", ...)

After all return, executor synthesizes:

---
**Multi-Advisor Synthesis** (Architecture + Security + Performance · Claude Opus 4.6)

**Architecture Advisor** recommends WebSocket with Redis Pub/Sub for fan-out...
**Security Advisor** flags: WebSocket connections need per-message auth tokens,
not just connection-time auth. Also recommends rate limiting per user...
**Performance Advisor** suggests connection pooling and message batching for
users with >100 subscriptions...

**Conflict:** Architecture suggests long-lived connections; Security prefers
short-lived with re-auth. **Resolution:** Use token refresh over WebSocket
with 15-min expiry.

**Proceeding with:** WebSocket + Redis Pub/Sub, per-message token refresh,
connection pooling. Let me know if you'd prefer a different approach.
---
```

## Example 5: Context Manager (Autonomous Trigger)

```
Executor thinks: This conversation is getting long. I've done 15+ tool calls,
explored multiple approaches, and we're losing context on key decisions.
→ Trigger Context Manager Advisor.

Executor says:
"Our conversation has grown large. Let me consult the **Context Manager**
(Claude Opus 4.6) to distill the key state so we can continue effectively."

Agent(
  description: "Context manager summarization",
  model: "opus",
  prompt: """
  You are a context management specialist...

  ## Current Task
  Building a CLI tool for database migrations with rollback support.

  ## Key Decisions Made So Far
  - Using TypeScript with Commander.js
  - PostgreSQL-specific (not abstracting for multiple DBs)
  - Migration files are timestamped SQL files
  - Chose file-based tracking over DB-based tracking table

  ## Current State
  - Migration runner: complete
  - Rollback: partially implemented (down migrations parse but don't execute)
  - CLI commands: `up`, `down`, `status` defined, only `up` works

  ## Active Problems
  - Down migration execution fails with "relation does not exist" because
    we're running them in wrong order (should be reverse chronological)

  ## Instructions
  [Context manager template]
  """
)
```

## Example 6: Changing Advisor Model

```
User: "Use sonnet as advisor for now, I want faster responses"

Executor: "Got it — switching advisor model to Claude Sonnet 4.6. Note that
Sonnet-as-advisor still provides value through structured analysis,
but architectural depth may be reduced compared to Opus."

# Subsequent advisor calls use model: "sonnet" instead of "opus"
```
