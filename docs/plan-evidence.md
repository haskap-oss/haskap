# Plan evidence

What each subscription's client reports about its plan tier, and the limits each tier has, as
Haskap reads them (`harness/providers/plan_names.py`, `harness/catalog/models.yaml` `plans`,
`plan_min`, `plan_context`; tested in `tests/subscriptions/test_tier_matrix.py`).

There is no Copilot, Kimi or GLM account to read from. Every value below comes from public
sources only: the provider's own docs (in English and, where the provider has a Chinese site, in
Chinese), its API description, its changelog, and open-source clients read at a fixed commit. All
were read on 2026-11-19.

**Confidence:**

- **Confirmed** means at least two independent primary sources agree.
- **Single source** means only one source states the value.
- **Unconfirmed** means no source states it.

Two sources count as independent only when they are different artifacts. Two artifacts from the
same company count as two sources only when they are different kinds of evidence, such as a docs
page and a client's fixtures. Where that applies, the table says so.

**When a value is unknown:** Haskap shows it as the client names it and refuses nothing for it.
A tier on no ladder gets no lower tier's window or minimum (`availability.plan_tier`,
`plan_refusal`, `plan_context`).

## 1. GitHub Copilot: `copilot_plan` and `access_type_sku`

These are the fields of GitHub's `copilot_internal/user` response. The Copilot CLI reports them
as `copilotUser` in `account.getCurrentAuth`.

| Plan | `copilot_plan` | `access_type_sku` | Sources | Confidence |
|---|---|---|---|---|
| Free | `individual` (live report); `free` (VS Code's simulated plan) | `free_limited_copilot` | A, C, D | Confirmed (the SKU decides the plan) |
| Student | `individual` (live report) or `individual_edu` | `free_educational_quota` | A, C, E, F | Confirmed |
| Pro | `individual` | `monthly_subscriber_quota`; annual `yearly_subscriber_quota` | A, C | Confirmed (the annual SKU is single source: C) |
| Pro+ | `individual_pro` | `plus_monthly_subscriber_quota`; annual `plus_yearly_subscriber_quota` | A, C | Confirmed (the annual SKU is single source: C) |
| Max | `individual_max` | `max_monthly_subscriber_quota` | A, C | Confirmed |
| Business | `business` | `copilot_for_business_seat_quota` | A (plan and SKU), C (plan) | Plan word confirmed; SKU single source |
| Enterprise | `enterprise` | `copilot_enterprise_seat_quota` (A); `copilot_enterprise_seat` (G's fixture) | A, C, G | Plan word confirmed; the two sources disagree on the SKU |
| No Copilot | `individual` or empty | `no_access` | A, G | Confirmed |
| Copilot access | not named by any client | none | B (seat `plan_type` "access"), H | Unconfirmed |

**Sources:**

- **A.** microsoft/vscode@2e46dbd1 (2026-11-19):
  `src/vs/workbench/services/chat/common/chatEntitlementService.ts`, in `getChatEntitlement`
  and `SIMULATED_PLANS`. This is GitHub's own client, under the MIT license.
- **B.** github/rest-api-description@c9c95fe3 (2026-11-17):
  `descriptions/api.github.com/api.github.com.json`. Its `copilot-seat-details.plan_type` takes
  the values business, enterprise, unknown and access. It does not describe
  `copilot_internal/user`.
- **C.** heikopanjas/token-torch@bc7cf44d (2026-11-19):
  `token-torch/Core/Utilities/PlanBranding.swift`. This is an independent client. Its PR #20
  (merged 2026-11-09) says that `individual` is ambiguous and the SKU decides.
- **D.** anomalyco/opencode issue #56355 (2026-10-17). A live Free account returned
  `copilot_plan: "individual"` and `access_type_sku: "free_limited_copilot"`.
- **E.** GitHub community discussion 208758 (2026-09-25). A live account returned
  `copilot_plan=individual` and `access_type_sku=free_educational_quota`.
- **F.** yetone/magpie issue #4547 (2026-10-31). It maps `individual_edu` and
  `free_educational_quota` to Education.
- **G.** BerriAI/litellm@245c3176:
  - `litellm/llms/github_copilot/per_user_auth.py` refuses `no_access`.
  - `tests/unit/llms/github_copilot/test_per_user_auth.py` has a fixture with
    `copilot_enterprise_seat`.
- **H.** https://docs.github.com/en/copilot/get-started/plans. It lists Free, Student, Pro ($10),
  Pro+ ($39), Max ($100), Business ($19), Enterprise ($39) and Copilot access ($0 with a GitHub
  Enterprise Cloud licence, or $10 standalone).

**Sources that name no plan words:** github.blog changelog 2026-03-13 (the Student plan) and
2026-06-01 (Max and the billing change). steipete/CodexBar@1f6da9be (`CopilotUsageFetcher.swift`)
shows `copilot_plan` capitalised as it is. zbirenbaum/copilot.lua and CopilotForXcode read the
plan through the language server and never parse these fields.

**What changed in Haskap:**

- A `no_access` SKU had been named "Pro". It now names no plan (`SKU_TIERS`).
- The tests now cover:
  - Free reported as `individual`
  - the annual Pro+ SKU
  - VS Code's Business and Enterprise SKUs, and LiteLLM's Enterprise SKU
  - Copilot access, shown as "Access" when it reports that word

## 2. Kimi: `userLevelName` on mainland China accounts

The Kimi Code CLI reads this from `/api/v1/oauth/userinfo`, where the field is
`user_level_name`.

| Finding | Sources | Confidence |
|---|---|---|
| Mainland accounts get the same Latin tier words as international ones. Kimi has no Chinese tier names and no codes in this field. | K1, K2, K3 | Confirmed |
| The tiers sold in China are Go, Plus, Pro, Max and Ultra. The legacy tiers are Andante, Moderato, Allegretto and Allegro. | K1 (Chinese and English pages) | Confirmed |
| A `REGION_CN` account (phone code +86) has `user_level_name: "Vivace"`, `user_level: 30` and `goods_version: 2`. | K2 | Single source (Kimi's own fixture) |
| The codes are separate fields: numeric `user_level` and `goods_version` 1 or 2. Kimi's clients treat 30 as the top tier, and anything at or below 10 (or 15 on v2) as free. | K2, K4 | Confirmed (both from Kimi) |
| Kimi's clients show the name as given. They have no list of tiers and no translation. | K2 (`UserMenu.vue`, `SettingsDialog.vue`) | Single source |
| The exact string each Chinese tier sends | none | Unconfirmed: no public payload for each tier, and reading one needs an account |

**Sources:**

- **K1.** Kimi's membership pages:
  - https://www.kimi.com/help/membership/membership-overview (Chinese): "当前国内新会员套餐为
    Go、Plus、Pro、Max、Ultra", and "Andante、Moderato、Allegretto、Allegro 为旧套餐".
  - /en/help/membership/membership-overview: "The current China plans are Go, Plus, Pro, Max,
    and Ultra".
  - /code/docs/kimi-code/membership.html, which uses the same Latin words inside Chinese text.
- **K2.** MoonshotAI/kimi-code@08c5413f (2026-11-19):
  - `packages/oauth/test/managed-userinfo.test.ts`: a `REGION_CN` fixture.
  - `packages/oauth/src/managed-userinfo.ts`, which parses `user_level_name`.
  - `packages/app-client/test/chat-gate-facade.test.ts`, with fixtures Andante at 15 and Allegro
    at 16 on v2.
  - `apps/desktop/src/renderer/components/UserMenu.vue`.
- **K3.** steipete/CodexBar@1f6da9be: `Sources/CodexBarCore/Providers/Kimi/KimiModels.swift`.
  This is an independent client that supports kimi.com China. It reads the web membership
  endpoint, maps the V1 codes (`LEVEL_FREE` to Adagio, `LEVEL_TRIAL` to Andante, `LEVEL_BASIC`
  to Moderato, `LEVEL_INTERMEDIATE` to Allegretto, `LEVEL_ADVANCED` to Allegro), and keeps any
  other value as it is. It is a different endpoint, but it shows that Kimi names its tiers in
  these Latin words.
- **K4.** MoonshotAI/kimi-code@08c5413f: `packages/app-core/src/lib/planUsage.ts`
  (`MAX_USER_LEVEL = 30`, `FREE_USER_LEVEL = 10`, `FREE_USER_LEVEL_V2 = 15`).

**What changed in Haskap:** nothing in behaviour. A name with Chinese around the tier word, such
as "Plus会员", still matches that tier. The tests add Vivace on a `REGION_CN` account and
userinfo carrying `userLevel` and `goodsVersion`. "Adagio" (the free tier, from K3 only) is on no
ladder, so it is shown as named and refused nothing.

## 3. K3.1 Pro: context window and maximum output

| Where | Tier | Context | Max output | Sources | Confidence |
|---|---|---|---|---|---|
| Kimi Platform (`kimi-k3.1-pro`) | none | 1,048,576 | 1,048,576; default 131,072 (`max_completion_tokens`) | P1 (English), P2 (Chinese), P3 | Confirmed |
| Kimi Platform (`kimi-k3.1-pro-highspeed`) | none | 1,048,576 | not stated | P1, P2 | Context confirmed; output unconfirmed |
| Kimi Code (`k3.1-pro`) | Pro / Allegretto and above (Max, Ultra, Allegro, Vivace) | 1,048,576 | not stated | C1 (English and Chinese), C2, C3 | Confirmed |
| Kimi Code (`k3.1-pro`) | Plus / Moderato | not stated: "Up to 1048576 (for higher-tier members)" | not stated | C1, C3 | Unconfirmed. Haskap holds 262,144, marked provisional |
| Kimi Code (`k3.1-pro-highspeed`) | Pro / Allegretto and above | 1,048,576 | not stated | C1, C2 | Context confirmed; output unconfirmed |
| Pinned Kimi Code CLI 2.1.1 | any | the account's list `context_length` | none declared | L1 | Read from the installed source |
| Kimi Code CLI 2.6 | any | the account's list `limit.context` | none declared (only from the person's config) | L2 | Read from the source |

**Sources:**

- **P1.** https://platform.kimi.ai/docs/guide/kimi-k3-1-pro-quickstart.md, under "Important
  limits": "`max_completion_tokens` defaults to 131072 and can be set up to 1048576", and "a
  1-million-token context window".
- **P2.** https://platform.kimi.com/docs/guide/kimi-k3-1-pro-quickstart.md (Chinese; it is where
  platform.moonshot.cn redirects): "`max_completion_tokens` 默认 131072，最大可设置为 1048576",
  and "上下文长度为 1M tokens".
- **P3.** https://platform.kimi.ai/docs/pricing/chat: "All K3 series models support a
  1,048,576-token context window".
- **C1.** https://www.kimi.com/code/docs/en/kimi-code/models.html and /code/docs/kimi-code/models.html.
  Both state "1M context for Pro and above" and "Allegretto and above", and "Up to 1048576 (for
  higher-tier members)". Neither gives a figure for Plus. The line Haskap quoted on 2026-10-16
  ("on a Moderato / Plus plan, k3 supports up to 256K") is no longer on either page.
- **C2.** https://www.kimi.com/code/docs/en/kimi-code/whats-new.html (2026-10-23, "K3.1 Pro
  Series is live").
- **C3.** /code/docs/en/kimi-code/membership.html and its Chinese page: "K3.1 Pro and K3 1M
  context: Allegretto and above / Pro and above".
- **L1.** `haskap-data/toolchains/kimi-code-2.1.1/node_modules/@moonshot-ai/kimi-code/dist/main.mjs`,
  read and not modified:
  - `toModelInfo$1` reads `context_length`.
  - `toManagedModelAlias` sets `maxContextSize` only.
  - The bundled models.dev table has no `k3.1-pro`.
- **L2.** MoonshotAI/kimi-code@08c5413f: `packages/oauth/src/managed-kimi-code.ts` `toModelInfo`
  and `packages/agent-core-v2/src/llm-adapter/model/completion-budget.ts`.
- **models.dev**, read 2026-11-19, gives output = context = 1,048,576 for both Kimi Code
  entries. It is a third-party aggregator, so it is not counted.

**What changed in Haskap:**

- `kimi/kimi-k3.1-pro` `max_output` changed from unknown to 1,048,576.
- The Kimi Code entries keep `max_output: null`, and Plus stays at 262,144 marked provisional.
  The comments now say that Kimi no longer states the 256K figure.
- An unknown tier, such as "Presto", gets no window from the plan, so it is never held to
  Plus's window. A tier not read yet gets the smallest window.

## 4. GLM Coding Plan tiers and `data.level`

| Tier | Sold by | `data.level` | Sources | Confidence |
|---|---|---|---|---|
| Lite (monthly, quarterly, yearly) | Z.ai, Zhipu (包月, 包季, 包年) | `lite` | Z1, Z2, Z3; levels from G1, G2 | Confirmed |
| Pro (monthly, quarterly, yearly) | Z.ai, Zhipu | `pro` | Z1, Z2, Z3; levels from G1, G2, G3 (a live read) | Confirmed |
| Max (monthly, quarterly, yearly) | Z.ai, Zhipu | `max` | Z1, Z2, Z3; levels from G1 | Single source for the level string (G1's table, keyed by level) |
| Team Standard Seat (团队标准版) | Z.ai, Zhipu | not documented | Z4, Z5 | Tier confirmed; level unconfirmed |
| Team Premium Seat (团队高级版) | Z.ai, Zhipu | not documented | Z4, Z5 | Tier confirmed; level unconfirmed |

Z.ai documents no other tier. "Legacy Lite, Pro and Max" moved to the current plans of the same
names (Z1).

**Sources:**

- **Z1.** https://docs.z.ai/devpack/transition.md. It gives prices for Lite, Pro and Max on
  monthly, quarterly and annual plans.
- **Z2.** https://docs.z.ai/devpack/overview.md, which names Lite, Pro, Max and the Team Plan.
  https://docs.z.ai/devpack/faq.md mentions "Lite Monthly Plan to a Lite Annual Plan".
- **Z3.** https://docs.bigmodel.cn/cn/coding-plan/overview.md ("Lite 套餐", "Pro 套餐", "Max 套餐")
  and /cn/coding-plan/notice/usage-revision.md ("个人套餐 | 包月 | 包季 9 折 | 包年 8 折").
- **Z4.** https://docs.z.ai/devpack/teamplan.md: "Standard Seat", "Premium Seat", "Monthly or
  annual purchases", and "Team Plan Key is independent".
- **Z5.** https://docs.bigmodel.cn/cn/coding-plan/team.md: "团队标准版" and "团队高级版".
- **G1.** yoshkin-kod/zai-usage@513d155f: `pi/zai-usage.ts` and `README.md`. Its fallback caps
  are keyed by `data.level`: `lite`, `pro`, `max`.
- **G2.** ManeFunction/opencode-zai-limits@8f4977af: `src/quota.ts`, which says "Plan level as
  sent ("lite", "pro", …)".
- **G3.** getpaseo/paseo issue #5057 (2026-09-18). It shows a verified live response for a Coding
  Pro plan: `{"code":200,"data":{"level":"pro","limits":[...CREDIT_LIMIT...]}}`.

zai-org/zai-coding-plugins@0446d0bb (`query-usage.mjs`), Z.ai's own plugin, reads the endpoint
but not `level`. Its docs say it is "only available for the Personal plan".

**What changed in Haskap:** nothing in behaviour. The ladder stays Lite, Pro, Max, and no GLM
model has a tier minimum. A Team seat's level, or any new word, is shown as named ("GLM Coding
Ultra" in the tests) and refused nothing. The models.yaml comment now names the billing periods
and the Team seats.
