# SplitMate AI API Test Cases

**Purpose:** regression plan for verifying the API after Docker PostgreSQL, Alembic, and API query changes. This is a test-case specification, not a report that the cases have passed. Execute it against a disposable PostgreSQL database and the local API after implementation; do not point destructive setup at a shared or production database.

## Test setup and shared assertions

Prepare two verified accounts (admin/member and non-member), an active group with at least three members, one archived group, expenses using equal/exact/percentage splits, pending and confirmed settlements, unread/read notifications, join requests, and recurring autopays. Configure email delivery with a mock or the development OTP bypass. Use unique idempotency keys per run.

For every protected endpoint, check: a valid owner/member receives the documented response; missing/invalid/expired bearer tokens receive `401`; an unrelated signed-in user cannot read or mutate private records; invalid input returns a client error; successful writes persist once and their response shape matches the existing API contract. For list endpoints, check ordering, limit/offset, and pagination metadata where supported. Compare monetary results to decimal expectations to the cent.

## Infrastructure and schema cases

| ID | Check | Expected result |
|---|---|---|
| DB-01 | Start PostgreSQL with `docker compose up -d postgres`; inspect health with `docker compose ps`. | Container becomes healthy; port is bound only to loopback; named volume is mounted. |
| DB-02 | Connect using `.env` `DATABASE_URL` and run `SELECT 1`. | Connection succeeds with the configured local credentials. |
| DB-03 | Run `alembic current`, `alembic heads`, then `alembic upgrade head` against an empty database. | Upgrade creates the full schema; exactly one head exists; current revision equals head. |
| DB-04 | Run `alembic upgrade head` a second time. | No error and no duplicate objects/data changes. |
| DB-05 | Create representative records, then upgrade from the previous revision. | Existing rows remain and new indexes/columns are present. |
| DB-06 | Stop and start the PostgreSQL service without removing the volume. | Data remains available; API readiness recovers. |
| DB-07 | Start the API with no database URL and with PostgreSQL stopped. | `/health` remains live; `/ready` returns `503`. |
| DB-08 | Inspect metadata/migrations for every model table and constraint. | Model and Alembic schema agree; FK, uniqueness, and idempotency constraints remain enforced. |

## AI assistant additions

| ID | Endpoint or flow | Test case and expected result |
|---|---|---|
| AI-NEW-01 | `POST /api/v1/ai/chat` | Send `hii` while Ollama is stopped. The API returns a friendly `GREETING` response without a provider call. |
| AI-NEW-02 | `POST /api/v1/ai/chat` | With Ollama available, ask to create a uniquely named group. The existing group validation runs; the owner becomes an active admin and the response includes the created group. A duplicate name returns a safe conflict message. |
| AI-NEW-03 | `GET /api/v1/ai/memory` | Unauthenticated request returns `401`; the signed-in user sees their preferred group or `null`. |
| AI-NEW-04 | `PATCH /api/v1/ai/memory` | Save an active group the user belongs to; the value persists. An unrelated or inactive group returns `404`; `{}` returns `422`; explicit `preferred_group_id: null` clears the preference. |
| AI-NEW-05 | `DELETE /api/v1/ai/memory` | Clears the preference and succeeds when memory is already empty. |
| AI-NEW-06 | AI task without group name | With a preferred group set, a supported task may use it; after membership removal or group archival, it is not used. Explicit group names take precedence. |
| AI-NEW-07 | `GENERAL_QUESTION` | Ask a question covered by project help. The answer cites only retrieved allowlisted Markdown documents; unknown citations are removed. No matching help returns the safe no-source response. |
| AI-NEW-08 | Conversation continuation | Ask an incomplete task, answer its clarification, and verify the last eight turns and stored clarification draft are used for that conversation only. |
| AI-NEW-09 | `GET /api/v1/ai/status` and chat | With Ollama reachable from the API container and the configured model installed, status reports available and a non-mutating chat request returns a persisted assistant reply. |

## Health and authentication APIs

| ID | Endpoint | Test case and expected result |
|---|---|---|
| H-01 | `GET /health` | Returns `200` and healthy service status without requiring PostgreSQL. |
| H-02 | `GET /ready` | Returns `200` only when configured PostgreSQL responds; otherwise `503`. |
| H-03 | `GET /api/v1/health` | Returns `200` and API version `v1`. |
| A-01 | `POST /api/v1/auth/register` | Valid unique email registers and queues/sends verification; duplicate email/username is safely rejected. |
| A-02 | `POST /api/v1/auth/verify-email` | Correct current OTP verifies account; wrong, expired, reused, and over-attempt OTPs fail. |
| A-03 | `POST /api/v1/auth/resend-verification` | Unverified account receives a new code subject to cooldown/rate limit; old active code is invalidated. |
| A-04 | `POST /api/v1/auth/password-reset/request` | Known and unknown addresses return non-enumerating response; IP/email rate limits apply. |
| A-05 | `POST /api/v1/auth/password-reset/verify` | Valid OTP establishes reset session cookie; invalid/reused OTP does not. |
| A-06 | `GET /api/v1/auth/password-reset/session` | Valid cookie returns active session; absent, revoked, or expired cookie is rejected. |
| A-07 | `POST /api/v1/auth/password-reset/session/revoke` | Revokes the session and clears cookie; replay cannot reset password. |
| A-08 | `POST /api/v1/auth/password-reset/confirm` | Valid session changes password and invalidates old access tokens; invalid session fails. |
| A-09 | `POST /api/v1/auth/login` | Verified account receives access token; wrong password, unknown, inactive, or unverified account is rejected safely. |
| A-10 | `GET /api/v1/auth/me` | Valid bearer restores current user; invalid token is `401`. |
| A-11 | `POST /api/v1/auth/change-password` | Correct current password changes password and invalidates prior token; incorrect current password fails. |
| A-12 | `POST /api/v1/auth/logout` | Authenticated request returns `204`; unauthenticated request returns `401`; frontend clears its local token (the stateless bearer token otherwise expires normally). |

## Groups, memberships, invitations, and join APIs

| ID | Endpoint | Test case and expected result |
|---|---|---|
| G-01 | `GET /api/v1/dashboard` | Returns only the caller’s active groups, recent active expenses, and correct aggregate owed totals. |
| G-02 | `GET /api/v1/groups` | Returns caller’s memberships with accurate member counts, ordering, and pagination. |
| G-03 | `POST /api/v1/groups` | Creates group, admin membership, invite link, and activity event atomically; normalized duplicate is `409`. |
| G-04 | `GET /api/v1/groups/{group_id}` | Member receives group details; non-member receives not found. |
| G-05 | `PATCH /api/v1/groups/{group_id}` | Authorized admin updates allowed fields; non-admin, invalid fields, and archived writes are rejected. |
| G-06 | `GET /api/v1/groups/{group_id}/members` | Member receives active members and roles only; non-member is denied. |
| G-07 | `DELETE /api/v1/groups/{group_id}/members/{member_id}` | Authorized removal follows financial/admin constraints; unauthorized or invalid removal is rejected. |
| G-08 | `GET /api/v1/groups/{group_id}/invite-links` | Admin gets current link status; non-admin is forbidden. |
| G-09 | `PATCH /api/v1/groups/{group_id}/invite-links` | Admin changes valid expiry; invalid option is rejected. |
| G-10 | `DELETE /api/v1/groups/{group_id}/invite-links` | Admin revokes link; repeated/unauthorized revoke is handled safely. |
| G-11 | `POST /api/v1/groups/{group_id}/invitations` | Admin invites by email or username; duplicate pending invite conflicts; notification/activity persist. |
| G-12 | `GET /api/v1/invitations` | Caller sees only invitations addressed to them; expired records are reported as expired. |
| G-13 | `POST /api/v1/invitations/{invitation_id}/{decision}` | Invitee can accept/decline a pending invite once; other user, invalid decision, or replay is rejected. |
| G-14 | `GET /api/v1/invite-links/{token}/preview` | Valid unexpired link returns public group preview; invalid/revoked/expired token is rejected. |
| G-15 | `POST /api/v1/invite-links/{token}/join-requests` | Authenticated non-member can request join; duplicate request and member rejoin are idempotently handled. |
| G-16 | `GET /api/v1/groups/{group_id}/join-codes` | Group member gets active status without exposing another group’s code. |
| G-17 | `POST /api/v1/groups/{group_id}/join-codes` | Authorized admin creates short-lived code; code is stored securely and expires. |
| G-18 | `DELETE /api/v1/groups/{group_id}/join-codes` | Admin revokes active code; non-admin cannot revoke. |
| G-19 | `POST /api/v1/join-codes/join` | Valid code joins or creates pending request according to group policy; invalid/expired/reused code fails. |
| G-20 | `GET /api/v1/groups/{group_id}/join-requests` | Admin receives pending requests; member/non-member without admin rights is forbidden. |
| G-21 | `POST /api/v1/groups/{group_id}/join-requests/{request_id}/{decision}` | Admin approves/rejects once; approval activates membership; duplicate review conflicts. |
| G-22 | `POST /api/v1/groups/{group_id}/join-requests/approve-all` | Admin approves all pending requests in one transaction; count and memberships match. |

## Expenses, analytics, balances, and settlements

| ID | Endpoint | Test case and expected result |
|---|---|---|
| F-01 | `GET /api/v1/groups/{group_id}/expenses` | Returns active expenses only, ordered newest first, with correct splits and pagination. |
| F-02 | `GET /api/v1/groups/{group_id}/analytics/expense-distribution` | Payer totals and percentages match active expenses; date filters, empty ranges, and invalid ranges behave correctly. |
| F-03 | `GET /api/v1/expenses` | Lists only active expenses from caller’s active groups; group name and pagination are correct. |
| F-04 | `POST /api/v1/groups/{group_id}/expenses` | Equal/exact/percentage splits persist to the cent; reject non-members, invalid totals/currency, duplicate participants; repeated idempotency key creates one expense. |
| F-05 | `GET /api/v1/expenses/{expense_id}` | Member receives expense with payer and split names; non-member cannot read it. |
| F-06 | `PATCH /api/v1/expenses/{expense_id}` | Authorized edit updates description/amount and conserves split total; unauthorized edit fails. |
| F-07 | `POST /api/v1/expenses/{expense_id}/void` | Authorized void excludes expense from balances/analytics but preserves history; repeat/unauthorized void is safe. |
| F-08 | `GET /api/v1/expenses/{expense_id}/history` | Group member sees audit events in order; non-member cannot inspect history. |
| F-09 | `GET /api/v1/groups/{group_id}/balances` | Aggregated balances include active expenses and confirmed settlements, exclude pending/voided records, and sum to zero. |
| F-10 | `GET /api/v1/balances` | Returns correct per-group caller position without querying unrelated groups. |
| F-11 | `GET /api/v1/groups/{group_id}/settlements` | Member sees settlements ordered newest first; non-member is denied. |
| F-12 | `GET /api/v1/groups/{group_id}/settlement-options` | Only members with positive available debt are offered; pending reservations reduce available amounts. |
| F-13 | `GET /api/v1/settlements` | Caller sees settlements only from their active groups. |
| F-14 | `GET /api/v1/settlements/{settlement_id}` | Group member sees settlement; non-member or missing ID is not found. |
| F-15 | `POST /api/v1/groups/{group_id}/settlements` | Valid proposal reserves available outstanding debt; reject self-settlement, overpayment, wrong currency; retry same idempotency key creates one row. |
| F-16 | `POST /api/v1/settlements/{settlement_id}/{action}` | Recipient confirms/rejects; creator cancels; other users, invalid actions, and repeated transitions are rejected. |

## Autopay, notifications, activity, profile, and AI APIs

| ID | Endpoint | Test case and expected result |
|---|---|---|
| P-01 | `POST /api/v1/groups/{group_id}/autopays` | Valid recurring request creates participants and notifications; reject inactive/non-member participants or invalid split/date. |
| P-02 | `GET /api/v1/autopays` | Caller sees autopays they created or participate in, with accurate participants, occurrences, and reminders. |
| P-03 | `POST /api/v1/autopays/{autopay_id}/{action}` | Exercise accept/decline/pause/resume/delete; enforce participant/creator rights and reject invalid/replayed states. |
| P-04 | Scheduler `process_autopays` | Repeated poll creates at most one occurrence/expense/reminder per unique key and uses participant timezone correctly. |
| P-05 | `GET /api/v1/notifications` | Returns only caller notifications with correct read and autopay state, order, and pagination. |
| P-06 | `GET /api/v1/notifications/unread-count` | Count matches caller’s unread rows only. |
| P-07 | `POST /api/v1/notifications/{notification_id}/read` | Owner marks read once; another user receives not found. |
| P-08 | `POST /api/v1/notifications/read-all` | Marks only caller’s unread records and returns accurate updated count. |
| P-09 | `GET /api/v1/activity` | Returns events from caller’s active groups only, with actor fallback and pagination. |
| P-10 | `GET /api/v1/users/me` | Returns caller profile and username cooldown metadata. |
| P-11 | `PATCH /api/v1/users/me` | Valid profile changes persist; duplicate/invalid username and cooldown violations fail. |
| AI-01 | `POST /api/v1/ai/voice/transcribe` | Valid supported file within 25 MB returns transcript; unsupported, empty, oversized, and unavailable model cases return expected errors. |
| AI-02 | `GET /api/v1/ai/status` | Authenticated caller receives service status; unauthenticated caller gets `401`. |
| AI-03 | `POST /api/v1/ai/chat` | Authenticated supported chat returns response and persists conversation/messages; model unavailable returns safe `503`. |
| AI-04 | `GET /api/v1/ai/conversations` | Returns only caller conversations in updated order, capped at 50. |
| AI-05 | `GET /api/v1/ai/conversations/{conversation_id}` | Owner receives messages/actions; another user or missing conversation gets not found. |
| AI-06 | `POST /api/v1/ai/actions/{action_id}/confirm` | Owner can confirm pending action once; duplicate confirmation returns prior result; other user cannot execute. |
| AI-07 | `POST /api/v1/ai/actions/{action_id}/cancel` | Owner cancels pending action; executed/expired action cannot be re-executed; other user gets not found. |

## Performance and consistency checks

| ID | Check | Expected result |
|---|---|---|
| PERF-01 | Compare query counts for expense list serialization at page sizes 1 and 20. | Query count stays bounded rather than increasing per expense or split. |
| PERF-02 | Compare query counts for dashboard/balances with 1 and 20 groups. | Balance aggregation query count stays bounded by query families, not group count. |
| PERF-03 | Capture PostgreSQL `EXPLAIN (ANALYZE, BUFFERS)` for active group expense list, join requests, settlements, notifications, and autopay scheduler queries. | New indexes are eligible and reduce work on representative data; no index is retained solely on assumption. |
| PERF-04 | Run concurrent expense creation with identical idempotency key and concurrent settlement transition. | Database constraints/row locks preserve one logical write and correct balances. |
| PERF-05 | Run representative frontend navigation and repeated reads. | React Query cache and request cancellation continue to work; API payloads and authorization are unchanged. |
