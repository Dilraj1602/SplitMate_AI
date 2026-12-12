import { expect, test } from '@playwright/test'

const apiBaseUrl = (process.env.LLM_API_BASE_URL ?? 'http://127.0.0.1:8000').replace(/\/$/, '')
const email = process.env.LLM_TEST_EMAIL
const password = process.env.LLM_TEST_PASSWORD

test('authenticated AI status and chat confirm the LLM is responding', async ({ request }) => {
  test.skip(
    !email || !password,
    'Set LLM_TEST_EMAIL and LLM_TEST_PASSWORD to a verified, dedicated test account.',
  )

  const loginResponse = await request.post(`${apiBaseUrl}/api/v1/auth/login`, {
    data: { email, password },
  })
  expect(loginResponse.status(), 'The configured LLM test account must be able to sign in.').toBe(200)

  const loginBody = await loginResponse.json() as {
    data?: { access_token?: string }
  }
  const accessToken = loginBody.data?.access_token
  expect(accessToken, 'The login response must include a bearer access token.').toBeTruthy()

  const headers = { Authorization: `Bearer ${accessToken}` }
  const statusResponse = await request.get(`${apiBaseUrl}/api/v1/ai/status`, {
    headers,
    timeout: 90_000,
  })
  expect(statusResponse.status(), 'The authenticated AI status endpoint must be available.').toBe(200)

  const statusBody = await statusResponse.json() as {
    data?: { available?: boolean; provider?: string; model?: string; message?: string }
  }
  expect(
    statusBody.data?.available,
    statusBody.data?.message ?? `LLM unavailable (${statusBody.data?.provider ?? 'unknown'} / ${statusBody.data?.model ?? 'unknown'}).`,
  ).toBe(true)

  const chatResponse = await request.post(`${apiBaseUrl}/api/v1/ai/chat`, {
    headers,
    timeout: 150_000,
    data: {
      message: 'This is an automated LLM health check. Reply with one short sentence confirming you are responding. Do not create or change any expense or other data.',
    },
  })
  expect(chatResponse.status(), 'A real chat completion must succeed after the status check.').toBe(200)

  const chatBody = await chatResponse.json() as {
    data?: { message?: string; conversation_id?: string }
  }
  expect(chatBody.data?.message?.trim(), 'The LLM chat response must contain a message.').toBeTruthy()
  expect(chatBody.data?.conversation_id, 'The API must persist the health-check conversation.').toBeTruthy()
})
