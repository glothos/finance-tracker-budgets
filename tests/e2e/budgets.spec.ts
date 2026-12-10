import { test, expect, type Page } from "./fixtures";
import {
  BUDGETS_API_ORIGIN,
  installBudgetsApiFake,
  type BudgetsApiFake,
} from "./budgets-api-fake";

// Budgets page (docs/contracts/browser-to-python-api.md). The Python API is
// faked in the browser (see budgets-api-fake.ts, spec Q24); these tests cover
// the page: CRUD, display states, error mapping and the cross-origin wiring.

const ORPHAN = (id: string, spent = 0, limit = 10000) => ({
  id,
  category_id: null,
  limit_minor: limit,
  spent_minor: spent,
});

async function openBudgets(page: Page) {
  await page.goto("/budgets");
  await expect(page).toHaveURL("/budgets");
  await expect(page.getByRole("heading", { name: "Budgets", exact: true })).toBeVisible();
}

function row(page: Page, name: string) {
  return page
    .getByRole("list", { name: "Budgets" })
    .getByRole("listitem", { name });
}

async function addBudget(page: Page, category: string, limit: string) {
  await page.getByRole("button", { name: "Add budget" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("heading", { name: "Add budget" })).toBeVisible();
  await dialog.getByLabel("Category").selectOption({ label: category });
  await dialog.getByLabel("Monthly limit").fill(limit);
  await dialog.getByRole("button", { name: "Create budget" }).click();
}

function lastCall(fake: BudgetsApiFake, method: string) {
  return fake.calls.filter((c) => c.method === method).at(-1);
}

test.describe("Budgets page", () => {
  test("is reachable from the sidebar and shows the empty state", async ({
    page,
    signedInUser: _u,
  }) => {
    const fake = await installBudgetsApiFake(page);
    await page.goto("/dashboard");
    await page.getByRole("link", { name: "Budgets" }).click();
    await expect(page).toHaveURL("/budgets");

    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
    await expect(page.getByTestId("budgets-usage")).toHaveText("0 of 3 budgets used");

    // The browser asked for its local month, with a bearer token, cross-origin.
    const list = lastCall(fake, "GET")!;
    expect(list.path).toBe("/budgets-api/v1/budgets");
    expect(list.authorization).toMatch(/^Bearer /);
  });

  test("the page CSP allows the Budgets API origin and nothing else extra", async ({
    page,
    signedInUser: _u,
  }) => {
    await installBudgetsApiFake(page);
    const response = await page.goto("/budgets");
    const csp = response!.headers()["content-security-policy"] ?? "";
    const connectSrc = csp.split("; ").find((d) => d.startsWith("connect-src "));
    expect(connectSrc).toBe(`connect-src 'self' ws: wss: ${BUDGETS_API_ORIGIN}`);
  });

  test("creates a budget and shows limit, spent and left", async ({
    page,
    signedInUser: _u,
  }) => {
    const fake = await installBudgetsApiFake(page);
    await openBudgets(page);

    await addBudget(page, "Groceries", "500");
    await expect(page.getByRole("dialog")).toBeHidden();

    const groceries = row(page, "Groceries");
    await expect(groceries).toBeVisible();
    await expect(groceries.getByTestId("budget-limit")).toHaveText("500.00 PLN");
    await expect(groceries.getByTestId("budget-spent")).toHaveText("0.00 PLN");
    await expect(groceries.getByTestId("budget-left")).toHaveText("500.00 PLN");
    await expect(page.getByTestId("budgets-usage")).toHaveText("1 of 3 budgets used");

    // Integer minor units on the wire, never a float or a string.
    const post = lastCall(fake, "POST")!;
    expect(post.body).toEqual({
      category_id: expect.any(String),
      limit_minor: 50000,
    });
  });

  test("a category that already has a budget is not offered again", async ({
    page,
    signedInUser: _u,
  }) => {
    await installBudgetsApiFake(page);
    await openBudgets(page);
    await addBudget(page, "Housing", "1200");
    await expect(row(page, "Housing")).toBeVisible();

    await page.getByRole("button", { name: "Add budget" }).click();
    const options = page.getByRole("dialog").getByLabel("Category").locator("option");
    await expect(options.filter({ hasText: "Groceries" })).toHaveCount(1);
    await expect(options.filter({ hasText: /^Housing$/ })).toHaveCount(0);
  });

  test("changes a budget's limit", async ({ page, signedInUser: _u }) => {
    const fake = await installBudgetsApiFake(page);
    await openBudgets(page);
    await addBudget(page, "Groceries", "500");

    await row(page, "Groceries").getByRole("button", { name: "Edit" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByRole("heading", { name: "Edit budget" })).toBeVisible();
    await expect(dialog.getByLabel("Monthly limit")).toHaveValue("500");
    await dialog.getByLabel("Monthly limit").fill("250,50");
    await dialog.getByRole("button", { name: "Save Changes" }).click();
    await expect(dialog).toBeHidden();

    await expect(row(page, "Groceries").getByTestId("budget-limit")).toHaveText(
      "250.50 PLN",
    );
    // Only the changed field is sent.
    expect(lastCall(fake, "PATCH")!.body).toEqual({ limit_minor: 25050 });
  });

  test("moves a budget to another category", async ({ page, signedInUser: _u }) => {
    const fake = await installBudgetsApiFake(page);
    await openBudgets(page);
    await addBudget(page, "Groceries", "500");

    await row(page, "Groceries").getByRole("button", { name: "Edit" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Category").selectOption({ label: "Housing" });
    await dialog.getByRole("button", { name: "Save Changes" }).click();
    await expect(dialog).toBeHidden();

    await expect(row(page, "Housing")).toBeVisible();
    await expect(row(page, "Groceries")).toHaveCount(0);
    expect(Object.keys(lastCall(fake, "PATCH")!.body as object)).toEqual([
      "category_id",
    ]);
  });

  test("removes a budget after confirmation, and cancel keeps it", async ({
    page,
    signedInUser: _u,
  }) => {
    await installBudgetsApiFake(page);
    await openBudgets(page);
    await addBudget(page, "Groceries", "500");

    await row(page, "Groceries").getByRole("button", { name: "Delete" }).click();
    let dialog = page.getByRole("alertdialog");
    await expect(dialog.getByRole("heading", { name: "Remove budget?" })).toBeVisible();
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(row(page, "Groceries")).toBeVisible();

    await row(page, "Groceries").getByRole("button", { name: "Delete" }).click();
    dialog = page.getByRole("alertdialog");
    await dialog.getByRole("button", { name: "Remove" }).click();
    await expect(dialog).toBeHidden();
    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
  });

  test("shows an over-budget budget", async ({ page, signedInUser: _u }) => {
    const fake = await installBudgetsApiFake(page);
    await openBudgets(page);
    await addBudget(page, "Groceries", "100");
    await expect(row(page, "Groceries")).toBeVisible();

    fake.budgets[0]!.spent_minor = 12550;
    await page.reload();

    const groceries = row(page, "Groceries");
    await expect(groceries.getByText("Over budget")).toBeVisible();
    await expect(groceries.getByTestId("budget-spent")).toHaveText("125.50 PLN");
    await expect(groceries.getByTestId("budget-left")).toHaveText(
      "Over by 25.50 PLN",
    );
  });

  test("spending exactly the limit is not over budget", async ({
    page,
    signedInUser: _u,
  }) => {
    const fake = await installBudgetsApiFake(page);
    await openBudgets(page);
    await addBudget(page, "Groceries", "100");
    await expect(row(page, "Groceries")).toBeVisible();
    fake.budgets[0]!.spent_minor = 10000;
    await page.reload();

    const groceries = row(page, "Groceries");
    await expect(groceries.getByTestId("budget-left")).toHaveText("0.00 PLN");
    await expect(groceries.getByText("Over budget")).toHaveCount(0);
  });

  test("shows a budget whose category was deleted and lets it be reassigned", async ({
    page,
    signedInUser: _u,
  }) => {
    const fake = await installBudgetsApiFake(page, {
      budgets: [ORPHAN("orphan-1", 0, 20000)],
    });
    await openBudgets(page);

    const orphan = row(page, "Category deleted");
    await expect(orphan).toBeVisible();
    await expect(orphan.getByTestId("budget-limit")).toHaveText("200.00 PLN");

    await orphan.getByRole("button", { name: "Edit" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByLabel("Category")).toHaveValue("");
    await dialog.getByLabel("Category").selectOption({ label: "Groceries" });
    await dialog.getByRole("button", { name: "Save Changes" }).click();
    await expect(dialog).toBeHidden();

    await expect(row(page, "Groceries")).toBeVisible();
    await expect(row(page, "Category deleted")).toHaveCount(0);
    expect(fake.budgets[0]!.category_id).not.toBeNull();
  });

  test("at the plan limit shows the number from the API, with no upsell", async ({
    page,
    signedInUser: _u,
  }) => {
    await installBudgetsApiFake(page, {
      maxBudgets: 3,
      budgets: [ORPHAN("o1"), ORPHAN("o2"), ORPHAN("o3")],
    });
    await openBudgets(page);
    await expect(page.getByTestId("budgets-usage")).toHaveText("3 of 3 budgets used");

    await addBudget(page, "Groceries", "50");
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByRole("alert")).toHaveText(
      "You can have at most 3 budgets.",
    );
    await expect(page.getByText(/upgrade|pro plan/i)).toHaveCount(0);
  });

  test("an unlimited plan shows no usage counter", async ({
    page,
    signedInUser: _u,
  }) => {
    await installBudgetsApiFake(page, { maxBudgets: null });
    await openBudgets(page);
    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
    await expect(page.getByTestId("budgets-usage")).toHaveCount(0);
  });

  test("validates the form before calling the API", async ({
    page,
    signedInUser: _u,
  }) => {
    const fake = await installBudgetsApiFake(page);
    await openBudgets(page);

    await page.getByRole("button", { name: "Add budget" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("button", { name: "Create budget" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("Choose a category.");

    await dialog.getByLabel("Category").selectOption({ label: "Groceries" });
    for (const bad of ["", "0", "-5", "abc"]) {
      await dialog.getByLabel("Monthly limit").fill(bad);
      await dialog.getByRole("button", { name: "Create budget" }).click();
      await expect(dialog.getByRole("alert")).toHaveText(
        "Enter an amount greater than 0.",
      );
    }
    await dialog.getByLabel("Monthly limit").fill("99999999");
    await dialog.getByRole("button", { name: "Create budget" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("The limit is too large.");

    expect(lastCall(fake, "POST")).toBeUndefined();
  });

  test("a category budgeted elsewhere meanwhile shows budget_exists", async ({
    page,
    signedInUser: _u,
  }) => {
    const fake = await installBudgetsApiFake(page);
    await openBudgets(page);
    fake.failNext(1, { status: 409, code: "budget_exists" });

    await addBudget(page, "Groceries", "100");
    await expect(page.getByRole("dialog").getByRole("alert")).toHaveText(
      "This category already has a budget.",
    );
  });

  test("a budget removed elsewhere refreshes the list with a notice", async ({
    page,
    signedInUser: _u,
  }) => {
    const fake = await installBudgetsApiFake(page);
    await openBudgets(page);
    await addBudget(page, "Groceries", "100");
    await expect(row(page, "Groceries")).toBeVisible();

    // Another tab removed it.
    fake.budgets = [];
    await row(page, "Groceries").getByRole("button", { name: "Delete" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Remove" }).click();

    await expect(page.getByRole("status")).toHaveText(
      "This budget no longer exists. The list has been refreshed.",
    );
    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
  });

  test("API unreachable shows an error state, and Try again recovers", async ({
    page,
    signedInUser: _u,
  }) => {
    const fake = await installBudgetsApiFake(page);
    fake.failNext(1, "network");
    await openBudgets(page);

    const error = page.getByRole("alert");
    await expect(error.getByRole("heading", { name: "Budgets could not be loaded." })).toBeVisible();
    await expect(error).toContainText("The budgets service is not reachable");
    await expect(page.getByRole("button", { name: "Add budget" })).toBeDisabled();

    await page.getByRole("button", { name: "Try again" }).click();
    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
    await expect(page.getByRole("button", { name: "Add budget" })).toBeEnabled();
  });

  test("a create that fails on the network keeps the dialog open with an error", async ({
    page,
    signedInUser: _u,
  }) => {
    const fake = await installBudgetsApiFake(page);
    await openBudgets(page);
    fake.failNext(1, "network");

    await addBudget(page, "Groceries", "100");
    await expect(page.getByRole("dialog").getByRole("alert")).toContainText(
      "The budgets service is not reachable",
    );
    expect(fake.budgets).toHaveLength(0);
  });

  test("one 401 is retried with a new token; two show an error", async ({
    page,
    signedInUser: _u,
  }) => {
    const fake = await installBudgetsApiFake(page);
    fake.failNext(1, { status: 401, code: "unauthorized" });
    await openBudgets(page);
    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
    expect(fake.calls.filter((c) => c.method === "GET")).toHaveLength(2);

    // Revoked session: the new token is rejected too.
    fake.failNext(2, { status: 401, code: "unauthorized" });
    await page.reload();
    await expect(page.getByRole("alert")).toContainText(
      "Your session could not be verified.",
    );
    // Not sent to the login page: the token endpoint itself still works.
    await expect(page).toHaveURL("/budgets");
  });

  test("a server error shows the generic message, not the API's English text", async ({
    page,
    signedInUser: _u,
  }) => {
    const fake = await installBudgetsApiFake(page);
    fake.failNext(1, { status: 500, code: "internal_error" });
    await openBudgets(page);
    const error = page.getByRole("alert");
    await expect(error).toContainText("Something went wrong. Try again.");
    await expect(error).not.toContainText("fake internal_error");
  });
});
