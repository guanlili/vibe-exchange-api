import assert from "node:assert/strict";
import test from "node:test";
import {
  buildTokenDancePrompt,
  validAppUrl,
} from "../src/features/works/tokendance-prompt.ts";

test("按报名原值生成归因头和固定模型，不改写地址", () => {
  const appUrl = "https://Example.com/Play/?v=One&mode=2";
  const model = "Provider/Model-2.5";
  assert.ok(validAppUrl(appUrl));
  const prompt = buildTokenDancePrompt(appUrl, model);
  assert.ok(prompt.includes(`X-App-URL: ${appUrl}\n`));
  assert.ok(prompt.includes(`固定模型 ID：${model}\n`));
  assert.ok(prompt.includes(`model 固定为 ${model}`));
  assert.match(prompt, /#td_key=/);
  assert.match(prompt, /&td_key=/);
  assert.match(prompt, /手动粘贴/);
  assert.doesNotMatch(prompt, /\?APIK=|<作品地址>/);
});

test("不把无效地址、凭据和玩家试玩链接复制给 AI", () => {
  for (const value of [
    "",
    "https://",
    "https://example.org:bad",
    "https://example.org/path with spaces",
    "https://user:pass@example.org/",
    "https://example.org/#td_key=TEST_ONLY",
    "https://example.org/?APIK=TEST_ONLY",
    "https://example.org/?v=1&td_key=TEST_ONLY",
    "https://example.org/" + "a".repeat(300),
  ]) {
    assert.equal(validAppUrl(value), false, value);
  }
});
