import { expect, test, type Page } from "@playwright/test";

async function login(page: Page, email = "dev@payments.example") {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill("shippilot");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
}

test("wrong password shows an error", async ({ page }) => {
  await page.goto("/login");
  await page.getByLabel("Password").fill("wrong");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toContainText("invalid email or password");
});

test("investigate a CI failure, approve the ticket, see the root cause", async ({ page }) => {
  await login(page);
  await page.getByRole("link", { name: "Agent runs" }).click();
  const form = page.getByRole("form", { name: "Start a run" });
  await form.getByLabel("Agent").selectOption("ci_investigator");
  await form.getByLabel("run_id").fill("9000");
  await form.getByRole("button", { name: "Run agent" }).click();

  // The agent pauses before its write action.
  await expect(page.getByText("Needs approval")).toBeVisible();
  await page.getByRole("link", { name: "Open approvals" }).click();
  const card = page.getByRole("article", { name: "Approval for tickets__create_issue" }).first();
  await card.getByRole("button", { name: "Approve" }).click();

  await page.getByRole("link", { name: "Agent runs" }).click();
  await page.getByRole("link", { name: "ci_investigator" }).first().click();
  const result = page.getByRole("region", { name: "Result" });
  await expect(result).toContainText("src/payments/refunds.py");
  await expect(result).toContainText("test_failure");
});

test("viewers can't start runs", async ({ page }) => {
  await login(page, "viewer@payments.example");
  await page.getByRole("link", { name: "Agent runs" }).click();
  await expect(page.getByRole("form", { name: "Start a run" })).toHaveCount(0);
});

test("code search returns the refund rules", async ({ page }) => {
  await login(page);
  await page.getByRole("link", { name: "Code search" }).click();
  await page.getByLabel("Search query").fill("REFUND_WINDOW_DAYS");
  await page.getByRole("button", { name: "Search" }).click();
  await expect(page.getByText("src/payments/refunds.py").first()).toBeVisible();
});

test("change impact shows dependents and the tests to run", async ({ page }) => {
  await login(page);
  await page.getByRole("link", { name: "Change impact" }).click();
  await page.getByLabel("Changed file").selectOption("src/payments/currency.py");
  await expect(page.getByRole("region", { name: "Affected files" })).toContainText("src/payments/api.py");
  await expect(page.getByRole("region", { name: "Tests to run" })).toContainText("tests/test_refunds.py");
});
