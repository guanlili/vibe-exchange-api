import assert from "node:assert/strict";
import test from "node:test";
import {
  buildTokenDancePrompt,
  appUrlFromDemo,
} from "../src/features/works/tokendance-prompt.ts";

test("复用演示地址生成归因头，保留查询参数，只去掉 Hash 路由", () => {
  const appUrl = "https://Example.com/Play/?v=One&mode=2";
  assert.equal(appUrlFromDemo(" " + appUrl + " "), appUrl);
  assert.equal(appUrlFromDemo(appUrl + "#/play?level=2"), appUrl);
  const prompt = buildTokenDancePrompt(appUrl);
  assert.ok(prompt.includes(`X-App-URL: ${appUrl}\n`));
  assert.match(prompt, /识别已有模型/);
  assert.match(prompt, /#td_key=/);
  assert.match(prompt, /&td_key=/);
  assert.match(prompt, /手动粘贴/);
  assert.doesNotMatch(prompt, /\?APIK=|<作品地址>/);
});

test("不把无效地址、凭据和玩家试玩链接复制给 AI", () => {
  for (const value of [
    "",
    "https://",
    "http://example.org",
    "https://example.org:bad",
    "https://example.org/path with spaces",
    "https://user:pass@example.org/",
    "https://example.org/#td_key=TEST_ONLY",
    "https://example.org/?APIK=TEST_ONLY",
    "https://example.org/?v=1&td_key=TEST_ONLY",
    "https://example.org/" + "a".repeat(300),
  ]) {
    assert.equal(appUrlFromDemo(value), "", value);
  }
});
