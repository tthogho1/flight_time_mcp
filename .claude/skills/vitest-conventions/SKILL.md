---
name: vitest-conventions
description: 実行手段=vitest のテスト実装プロファイル（配置・命名・トレーサビリティ・モック方針・描画テスト・実行コマンド/レポート・Tの症状カタログ・診断方法）。test-to-code が vitest（フロントエンドの TypeScript / React のテスト）でコードを書くとき、test-runner が vitest で診断するときに必ず参照する。Vitest + React Testing Library + jsdom を前提とする。
---

# 実装プロファイル：vitest（Vitest + React Testing Library + jsdom）

実行手段=vitest のときの**ツール固有の作法**をまとめる。ループ・分類スキーム（T/I/E）・「assert を緩めない」「ID対応」などツール非依存の原則は [[test-loop]] / test-to-code / test-runner 側が持つ。本書はそれらを **vitest で具体化**する。

## ディレクトリ・配置
- テストは**対象と同じ場所**に置く（詳細設計 3-1）: `frontend/src/**/<対象>.test.ts`（関数）/ `<対象>.test.tsx`（コンポーネント）
- 共通の設定: `frontend/src/test/setup.ts`（`@testing-library/jest-dom/vitest` を読み込み済み）
- テスト用の補助（描画ヘルパーなど）: `frontend/src/test/`
- 設定は `frontend/vite.config.ts` の `test`（`environment: 'jsdom'`、`globals: true`）
- レポートの出力先: `frontend/tests/reports/junit.xml`（JUnit）

## 命名・トレーサビリティ
- テスト名は「ケースID テスト内容」（例: `it('UT-FAPI-001 ApiError が status/code/message/details を保持する', ...)`）
- `describe` で対象（関数・コンポーネント）単位にグルーピング
- **先頭のケースIDが仕様書との紐づけキー**。JUnit の `<testcase name>` で仕様書と突合できるよう体裁を崩さない

## モック・決定性方針（フレーキー禁止）
- `fetch` → `vi.stubGlobal('fetch', vi.fn(...))`。`Response` は jsdom/Node の `new Response(body, { status, headers })` で作る。各テスト後に `vi.unstubAllGlobals()` / `vi.restoreAllMocks()`
- 時刻 → `vi.useFakeTimers()` / `vi.setSystemTime()`（使ったら `vi.useRealTimers()` で戻す）
- モジュールの差し替え → `vi.mock('<path>', ...)`（ファイル先頭に巻き上げられる点に注意）
- ルーティングを伴うコンポーネントは `MemoryRouter`（`react-router`）で包み、`initialEntries` で URL を固定する
- TanStack Query を使うコンポーネントは、テストごとに新しい `QueryClient`（`retry: false`）を作って Provider で包む
- **単体は対象の責務に閉じ依存をモックする。**ブラウザでの実描画やサーバーとの連携は、結合・総合（playwright）で確認する

## 描画テストの書き方
- 描画は `render`、要素の取得は `screen.getByRole` / `getByText` / `getByLabelText` を優先する（`container.querySelector` は最終手段）
- ユーザー操作は `fireEvent` か `@testing-library/user-event`（導入済みなら）を使う
- 非同期の表示は `findBy*` / `waitFor` で待つ（固定時間の待機は禁止）
- アサーションは jest-dom のマッチャー（`toBeInTheDocument`、`toHaveAttribute`、`toHaveTextContent` など）を使う

## 実行コマンド・レポート（結果の正本）
- 実行は `frontend/` で `npx vitest run`（`npm test` と同じ）
- JUnit: `npx vitest run --reporter=default --reporter=junit --outputFile.junit=tests/reports/junit.xml`
- 結果は仕様書に書き戻さず、JUnit を正本とする

## 雛形
```ts
import { afterEach, describe, expect, it, vi } from 'vitest';
import { getJson, ApiError } from './client';

describe('getJson', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('UT-FAPI-010 ErrorResponse を ApiError に変換する', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ code: 'not_found', message: 'x' }), { status: 404 }),
      ),
    );
    await expect(getJson('/collections/1')).rejects.toMatchObject({
      status: 404,
      code: 'not_found',
    });
  });
});
```

## test-runner 向け：Tの症状カタログと診断方法
失敗時、**出力のアサーション差分・スタックトレース・収集エラーを読んで**分類する（実画面確認は不要）。

| 症状 | 分類 | 例 |
|---|---|---|
| モックの後始末漏れで、別のテストの結果に依存する | **T** | `vi.stubGlobal` を戻さず次のテストが失敗 → `afterEach` で戻す |
| 非同期の表示を待たずに検査している | **T** | `getBy*` で即時取得して失敗 → `findBy*` / `waitFor` にする |
| Router / QueryClient の Provider で包んでいない | **T** | `useNavigate() may be used only in the context of a <Router>` |
| 取得方法が実際の DOM と合わない | **T** | role や name の推測違い → 対象のコンポーネントの JSX を読んで合わせる |
| 仕様書の期待値と実装の挙動が食い違う | **I** | 仕様は MSG-E02 を期待するが、実装は MSG-E01 を返す |
| 収集エラー（import・型・構文）、依存の欠落 | **E** | `Cannot find module`、jsdom 未導入 |

T の直し方（test-to-code 向け）：**期待値（expect）は変えず、テスト側の前提（モック・待ち方・取得方法）を直す**。
