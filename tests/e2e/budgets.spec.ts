import type { Browser, Request, Route } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { strFromU8, unzipSync } from "fflate";
import { test, expect, type Page } from "./fixtures";
import { APP_ORIGIN, BUDGETS_API_ORIGIN } from "./test-env";

// Budgets page against the real Python Budgets API
// (docs/contracts/browser-to-python-api.md). Playwright starts uvicorn on
// BUDGETS_API_ORIGIN and the Node app on the same fresh Postgres test
// database (playwright.config.ts, global-setup.ts), so budgets, categories,
// transactions and plans set up through the app are what the API reads.
//
// Every interaction goes through the UI the way a user would: spending comes
// from transactions added on the Transactions page, orphaned budgets from
// deleting a category on the Categories page, "changed elsewhere" from a
// second tab. Only the failures the real API cannot be made to produce on
// demand (unreachable network, a rejected token, a 500) are injected with
// page.route(); every other request in those tests still reaches the API.

const API_PREFIX = "/budgets-api/v1";

// --- dates (the browser and the test runner share the machine's zone) ---

function pad(n: number): string {
  return String(n).padStart(2, "0");
}

/** Today, local, as the transaction form's datetime-local value. */
function todayAtNoon(): string {
  const d = new Date();
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T12:00`;
}

/** The 15th of last month, local. */
function lastMonthAtNoon(): string {
  const d = new Date();
  const last = new Date(d.getFullYear(), d.getMonth() - 1, 15);
  return `${last.getFullYear()}-${pad(last.getMonth() + 1)}-15T12:00`;
}

function currentLocalMonth(): string {
  const d = new Date();
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}`;
}

function currentMonthTitle(): string {
  return new Date().toLocaleString("en-US", { month: "long", year: "numeric" });
}

function unique(prefix: string): string {
  return `${prefix} ${Math.random().toString(36).slice(2, 8)}`;
}

// --- Budgets page ---

async function openBudgets(page: Page) {
  await page.goto("/budgets");
  await expect(page).toHaveURL("/budgets");
  await expect(page.getByRole("heading", { name: "Budgets", exact: true })).toBeVisible();
  // Loaded: the list, the empty state or the error state.
  await expect(page.getByText("Loading budgets...")).toHaveCount(0);
}

function row(page: Page, name: string) {
  return page.getByRole("list", { name: "Budgets" }).getByRole("listitem", { name });
}

async function openAddDialog(page: Page) {
  await page.getByRole("button", { name: "Add budget" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("heading", { name: "Add budget" })).toBeVisible();
  return dialog;
}

async function addBudget(page: Page, category: string, limit: string) {
  const dialog = await openAddDialog(page);
  await dialog.getByLabel("Category").selectOption({ label: category });
  await dialog.getByLabel("Monthly limit").fill(limit);
  await dialog.getByRole("button", { name: "Create budget" }).click();
}

/** Adds a budget and waits until it is listed. */
async function createBudget(page: Page, category: string, limit: string) {
  await addBudget(page, category, limit);
  await expect(page.getByRole("dialog")).toBeHidden();
  await expect(row(page, category)).toBeVisible();
}

// --- the rest of the app, as a user would use it ---

async function addExpense(
  page: Page,
  opts: {
    description: string;
    amount: string;
    category: string;
    date?: string;
    income?: boolean;
  },
) {
  await page.goto("/transactions");
  await expect(page).toHaveURL("/transactions");
  await page.getByRole("banner").getByRole("button", { name: "Add Transaction" }).click();
  const modal = page.getByRole("dialog", { name: "New Transaction" });
  await modal.getByLabel("Date").fill(opts.date ?? todayAtNoon());
  await modal.getByLabel("Description").fill(opts.description);
  await modal.getByRole("spinbutton", { name: "Amount", exact: true }).fill(opts.amount);
  await modal.getByLabel("Account").selectOption("Main (PLN)");
  await modal.getByLabel("Category").selectOption({ label: opts.category });
  if (opts.income) await modal.getByLabel("Income").check();
  await modal.getByRole("button", { name: "Create Transaction" }).click();
  await expect(modal).toBeHidden();
  await expect(page.getByRole("table").getByText(opts.description)).toBeVisible();
}

async function createCategory(page: Page, name: string) {
  await page.goto("/categories");
  await page.getByRole("button", { name: "Add Category" }).click();
  await page.getByLabel("Name").fill(name);
  await page.getByRole("button", { name: "Create Category" }).click();
  await expect(page.getByRole("heading", { name: "Create Category" })).toBeHidden();
  await expect(page.getByTestId("category-row").filter({ hasText: name })).toBeVisible();
}

async function deleteCategory(page: Page, name: string) {
  await page.goto("/categories");
  const categoryRow = page.getByTestId("category-row").filter({ hasText: name });
  await categoryRow.getByTestId("delete-category").click();
  await page
    .getByRole("alertdialog", { name: "Delete Category" })
    .getByRole("button", { name: "Delete" })
    .click();
  await expect(page.getByTestId("category-row").filter({ hasText: name })).toHaveCount(0);
}

/** A second tab of the same signed-in user. */
async function openSecondTab(page: Page): Promise<Page> {
  const other = await page.context().newPage();
  await other.goto("/budgets");
  await other.waitForLoadState("networkidle");
  await expect(other.getByText("Loading budgets...")).toHaveCount(0);
  return other;
}

async function newSignedInUser(browser: Browser): Promise<Page> {
  const context = await browser.newContext({ baseURL: APP_ORIGIN });
  const page = await context.newPage();
  const res = await page.request.post("/test-create-user?seed=defaults");
  expect(res.ok()).toBe(true);
  return page;
}

// --- observing the real API traffic ---

interface ApiCall {
  method: string;
  path: string;
  search: string;
  authorization: string | null;
  body: unknown;
}

/** Records every request the page sends to the Budgets API (no preflights).
 * Observation only: requests are not modified. */
function recordApiCalls(page: Page): ApiCall[] {
  const calls: ApiCall[] = [];
  page.on("request", (request: Request) => {
    const url = new URL(request.url());
    if (url.origin !== BUDGETS_API_ORIGIN || request.method() === "OPTIONS") return;
    let body: unknown = null;
    try {
      body = request.postDataJSON();
    } catch {
      body = request.postData();
    }
    calls.push({
      method: request.method(),
      path: url.pathname,
      search: url.search,
      authorization: request.headers().authorization ?? null,
      body,
    });
  });
  return calls;
}

const CORS = { "Access-Control-Allow-Origin": APP_ORIGIN, Vary: "Origin" };

type Fault = "network" | { status: number; code: string };

/** Answers the next `count` matching API requests with `fault` instead of
 * the API; preflights and every later request go to the real API. */
async function injectFaults(page: Page, method: string, count: number, fault: Fault) {
  let left = count;
  await page.route(`${BUDGETS_API_ORIGIN}/**`, async (route: Route) => {
    const request = route.request();
    if (request.method() !== method || left === 0) {
      await route.continue();
      return;
    }
    left -= 1;
    if (fault === "network") {
      await route.abort("connectionrefused");
      return;
    }
    const path = new URL(request.url()).pathname;
    await route.fulfill({
      status: fault.status,
      headers: { ...CORS, "Content-Type": "application/problem+json" },
      body: JSON.stringify({
        type: `urn:finance-tracker:problem:${fault.code}`,
        title: fault.code,
        status: fault.status,
        detail: `injected ${fault.code}`,
        instance: path,
        error: `injected ${fault.code}`,
        code: fault.code,
      }),
    });
  });
}

test.describe("Budgets page", () => {
  test("is reachable from the sidebar and shows the empty state for this month", async ({
    page,
    signedInUser: _u,
  }) => {
    const calls = recordApiCalls(page);
    await page.goto("/dashboard");
    await page.getByRole("link", { name: "Budgets" }).click();
    await expect(page).toHaveURL("/budgets");

    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
    await expect(page.getByTestId("budgets-usage")).toHaveText("0 of 3 budgets used");
    await expect(page.getByText(`Spending in ${currentMonthTitle()}`)).toBeVisible();

    // The browser asked the API for its local month, with a bearer token.
    const list = calls.find((c) => c.method === "GET")!;
    expect(list.path).toBe(`${API_PREFIX}/budgets`);
    expect(list.search).toBe(`?month=${currentLocalMonth()}`);
    expect(list.authorization).toMatch(/^Bearer /);
  });

  test("the page CSP allows the Budgets API origin and nothing else extra", async ({
    page,
    signedInUser: _u,
  }) => {
    const response = await page.goto("/budgets");
    const csp = response!.headers()["content-security-policy"] ?? "";
    const connectSrc = csp.split("; ").find((d) => d.startsWith("connect-src "));
    expect(connectSrc).toBe(`connect-src 'self' ws: wss: ${BUDGETS_API_ORIGIN}`);
  });

  test("creates a budget, shows limit, spent and left, and keeps it after a reload", async ({
    page,
    signedInUser: _u,
  }) => {
    const calls = recordApiCalls(page);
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
    const post = calls.find((c) => c.method === "POST")!;
    expect(post.path).toBe(`${API_PREFIX}/budgets`);
    expect(post.body).toEqual({ category_id: expect.any(String), limit_minor: 50000 });

    await page.reload();
    await expect(row(page, "Groceries").getByTestId("budget-limit")).toHaveText("500.00 PLN");
    await expect(page.getByTestId("budgets-usage")).toHaveText("1 of 3 budgets used");
  });

  test("cancelling the add dialog creates nothing", async ({ page, signedInUser: _u }) => {
    const calls = recordApiCalls(page);
    await openBudgets(page);

    const dialog = await openAddDialog(page);
    await dialog.getByLabel("Category").selectOption({ label: "Groceries" });
    await dialog.getByLabel("Monthly limit").fill("100");
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toBeHidden();

    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
    await page.reload();
    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
  });

  test("a category that already has a budget is not offered again", async ({
    page,
    signedInUser: _u,
  }) => {
    await openBudgets(page);
    await createBudget(page, "Housing", "1200");

    const dialog = await openAddDialog(page);
    const options = dialog.getByLabel("Category").locator("option");
    await expect(options.filter({ hasText: /^Groceries$/ })).toHaveCount(1);
    await expect(options.filter({ hasText: /^Housing$/ })).toHaveCount(0);
  });

  test("changes a budget's limit", async ({ page, signedInUser: _u }) => {
    const calls = recordApiCalls(page);
    await openBudgets(page);
    await createBudget(page, "Groceries", "500");

    await row(page, "Groceries").getByRole("button", { name: "Edit" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByRole("heading", { name: "Edit budget" })).toBeVisible();
    await expect(dialog.getByLabel("Monthly limit")).toHaveValue("500");
    await dialog.getByLabel("Monthly limit").fill("250,50");
    await dialog.getByRole("button", { name: "Save Changes" }).click();
    await expect(dialog).toBeHidden();

    await expect(row(page, "Groceries").getByTestId("budget-limit")).toHaveText("250.50 PLN");
    await expect(row(page, "Groceries").getByTestId("budget-left")).toHaveText("250.50 PLN");
    // Only the changed field is sent.
    expect(calls.find((c) => c.method === "PATCH")!.body).toEqual({ limit_minor: 25050 });

    await page.reload();
    await expect(row(page, "Groceries").getByTestId("budget-limit")).toHaveText("250.50 PLN");
  });

  test("saving an unchanged budget closes the dialog without a request", async ({
    page,
    signedInUser: _u,
  }) => {
    const calls = recordApiCalls(page);
    await openBudgets(page);
    await createBudget(page, "Groceries", "500");

    await row(page, "Groceries").getByRole("button", { name: "Edit" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("button", { name: "Save Changes" }).click();
    await expect(dialog).toBeHidden();
    expect(calls.filter((c) => c.method === "PATCH")).toHaveLength(0);
    await expect(row(page, "Groceries").getByTestId("budget-limit")).toHaveText("500.00 PLN");
  });

  test("moves a budget to another category", async ({ page, signedInUser: _u }) => {
    const calls = recordApiCalls(page);
    await openBudgets(page);
    await createBudget(page, "Groceries", "500");

    await row(page, "Groceries").getByRole("button", { name: "Edit" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Category").selectOption({ label: "Housing" });
    await dialog.getByRole("button", { name: "Save Changes" }).click();
    await expect(dialog).toBeHidden();

    await expect(row(page, "Housing")).toBeVisible();
    await expect(row(page, "Housing").getByTestId("budget-limit")).toHaveText("500.00 PLN");
    await expect(row(page, "Groceries")).toHaveCount(0);
    expect(Object.keys(calls.find((c) => c.method === "PATCH")!.body as object)).toEqual([
      "category_id",
    ]);

    await page.reload();
    await expect(row(page, "Housing")).toBeVisible();
    await expect(row(page, "Groceries")).toHaveCount(0);
  });

  test("removes a budget after confirmation, and cancel keeps it", async ({
    page,
    signedInUser: _u,
  }) => {
    await openBudgets(page);
    await createBudget(page, "Groceries", "500");

    await row(page, "Groceries").getByRole("button", { name: "Delete" }).click();
    let dialog = page.getByRole("alertdialog");
    await expect(dialog.getByRole("heading", { name: "Remove budget?" })).toBeVisible();
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toBeHidden();
    await expect(row(page, "Groceries")).toBeVisible();

    await row(page, "Groceries").getByRole("button", { name: "Delete" }).click();
    dialog = page.getByRole("alertdialog");
    await dialog.getByRole("button", { name: "Remove" }).click();
    await expect(dialog).toBeHidden();
    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
    await expect(page.getByTestId("budgets-usage")).toHaveText("0 of 3 budgets used");

    await page.reload();
    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
  });

  test("counts this month's expenses in the category and its subcategories only", async ({
    page,
    signedInUser: _u,
  }) => {
    await openBudgets(page);
    await createBudget(page, "Groceries", "100");

    // Counted: expenses this month in Groceries and in a subcategory.
    await addExpense(page, { description: "Market", amount: "30.00", category: "Groceries" });
    await addExpense(page, { description: "Carrots", amount: "20.50", category: "— Vegetables" });
    // Not counted: another category, last month, income.
    await addExpense(page, { description: "Rent", amount: "40.00", category: "Housing" });
    await addExpense(page, {
      description: "Last month shop",
      amount: "99.00",
      category: "Groceries",
      date: lastMonthAtNoon(),
    });
    await addExpense(page, {
      description: "Refund",
      amount: "500.00",
      category: "Groceries",
      income: true,
    });

    await openBudgets(page);
    const groceries = row(page, "Groceries");
    await expect(groceries.getByTestId("budget-spent")).toHaveText("50.50 PLN");
    await expect(groceries.getByTestId("budget-left")).toHaveText("49.50 PLN");
    await expect(groceries.getByText("Over budget")).toHaveCount(0);
  });

  test("shows an over-budget budget", async ({ page, signedInUser: _u }) => {
    await openBudgets(page);
    await createBudget(page, "Groceries", "100");

    await addExpense(page, { description: "Big shop", amount: "125.50", category: "Groceries" });

    await openBudgets(page);
    const groceries = row(page, "Groceries");
    await expect(groceries.getByText("Over budget")).toBeVisible();
    await expect(groceries.getByTestId("budget-spent")).toHaveText("125.50 PLN");
    await expect(groceries.getByTestId("budget-left")).toHaveText("Over by 25.50 PLN");

    // Raising the limit above the spending clears it.
    await groceries.getByRole("button", { name: "Edit" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Monthly limit").fill("200");
    await dialog.getByRole("button", { name: "Save Changes" }).click();
    await expect(dialog).toBeHidden();
    await expect(groceries.getByText("Over budget")).toHaveCount(0);
    await expect(groceries.getByTestId("budget-left")).toHaveText("74.50 PLN");
  });

  test("spending exactly the limit is not over budget", async ({ page, signedInUser: _u }) => {
    await openBudgets(page);
    await createBudget(page, "Groceries", "100");

    await addExpense(page, { description: "Exact shop", amount: "100.00", category: "Groceries" });

    await openBudgets(page);
    const groceries = row(page, "Groceries");
    await expect(groceries.getByTestId("budget-spent")).toHaveText("100.00 PLN");
    await expect(groceries.getByTestId("budget-left")).toHaveText("0.00 PLN");
    await expect(groceries.getByText("Over budget")).toHaveCount(0);
  });

  test("a budget whose category was deleted is shown and can be reassigned", async ({
    page,
    signedInUser: _u,
  }) => {
    const trip = unique("Trip");
    await createCategory(page, trip);
    await openBudgets(page);
    await createBudget(page, trip, "200");

    await deleteCategory(page, trip);

    await openBudgets(page);
    const orphan = row(page, "Category deleted");
    await expect(orphan).toBeVisible();
    await expect(orphan.getByTestId("budget-limit")).toHaveText("200.00 PLN");
    await expect(orphan).toContainText("Edit the budget to pick another category, or remove it.");
    // An orphan still counts toward the plan's limit.
    await expect(page.getByTestId("budgets-usage")).toHaveText("1 of 3 budgets used");

    await orphan.getByRole("button", { name: "Edit" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByLabel("Category")).toHaveValue("");
    await dialog.getByLabel("Category").selectOption({ label: "Groceries" });
    await dialog.getByRole("button", { name: "Save Changes" }).click();
    await expect(dialog).toBeHidden();

    await expect(row(page, "Groceries")).toBeVisible();
    await expect(row(page, "Groceries").getByTestId("budget-limit")).toHaveText("200.00 PLN");
    await expect(row(page, "Category deleted")).toHaveCount(0);
  });

  test("a budget whose category was deleted can be removed", async ({
    page,
    signedInUser: _u,
  }) => {
    const trip = unique("Trip");
    await createCategory(page, trip);
    await openBudgets(page);
    await createBudget(page, trip, "200");
    await deleteCategory(page, trip);

    await openBudgets(page);
    await row(page, "Category deleted").getByRole("button", { name: "Delete" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Remove" }).click();
    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
  });

  test("at the free plan's limit shows the number from the API, with no upsell", async ({
    page,
    signedInUser: _u,
  }) => {
    await openBudgets(page);
    await createBudget(page, "Groceries", "50");
    await createBudget(page, "Housing", "50");
    await createBudget(page, "Transport", "50");
    await expect(page.getByTestId("budgets-usage")).toHaveText("3 of 3 budgets used");

    await addBudget(page, "Health", "50");
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByRole("alert")).toHaveText("You can have at most 3 budgets.");
    await expect(page.getByText(/upgrade|pro plan/i)).toHaveCount(0);

    await dialog.getByRole("button", { name: "Cancel" }).click();
    await page.reload();
    await expect(row(page, "Health")).toHaveCount(0);
    await expect(page.getByTestId("budgets-usage")).toHaveText("3 of 3 budgets used");
  });

  test("the Pro plan has no usage counter and no budget limit", async ({
    page,
    signedInUser: _u,
  }) => {
    const res = await page.request.post("/test-set-plan?plan=pro");
    expect(res.ok()).toBe(true);
    await openBudgets(page);
    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
    await expect(page.getByTestId("budgets-usage")).toHaveCount(0);

    for (const category of ["Groceries", "Housing", "Transport", "Health"]) {
      await createBudget(page, category, "50");
    }
    await expect(page.getByRole("list", { name: "Budgets" }).getByRole("listitem")).toHaveCount(4);
    await expect(page.getByTestId("budgets-usage")).toHaveCount(0);
  });

  test("validates the form before calling the API", async ({ page, signedInUser: _u }) => {
    const calls = recordApiCalls(page);
    await openBudgets(page);

    const dialog = await openAddDialog(page);
    await dialog.getByRole("button", { name: "Create budget" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("Choose a category.");

    await dialog.getByLabel("Category").selectOption({ label: "Groceries" });
    for (const bad of ["", "0", "-5", "abc"]) {
      await dialog.getByLabel("Monthly limit").fill(bad);
      await dialog.getByRole("button", { name: "Create budget" }).click();
      await expect(dialog.getByRole("alert")).toHaveText("Enter an amount greater than 0.");
    }
    await dialog.getByLabel("Monthly limit").fill("99999999");
    await dialog.getByRole("button", { name: "Create budget" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("The limit is too large.");

    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
  });

  test("validates the edit form before calling the API", async ({
    page,
    signedInUser: _u,
  }) => {
    const calls = recordApiCalls(page);
    await openBudgets(page);
    await createBudget(page, "Groceries", "500");

    await row(page, "Groceries").getByRole("button", { name: "Edit" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Monthly limit").fill("0");
    await dialog.getByRole("button", { name: "Save Changes" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("Enter an amount greater than 0.");
    expect(calls.filter((c) => c.method === "PATCH")).toHaveLength(0);

    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(row(page, "Groceries").getByTestId("budget-limit")).toHaveText("500.00 PLN");
  });

  test("a category budgeted in another tab meanwhile shows budget_exists", async ({
    page,
    signedInUser: _u,
  }) => {
    await openBudgets(page);
    const dialog = await openAddDialog(page);
    await dialog.getByLabel("Category").selectOption({ label: "Groceries" });
    await dialog.getByLabel("Monthly limit").fill("100");

    const other = await openSecondTab(page);
    await createBudget(other, "Groceries", "300");
    await other.close();

    await dialog.getByRole("button", { name: "Create budget" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("This category already has a budget.");
  });

  test("a category deleted in another tab meanwhile shows category_not_found", async ({
    page,
    signedInUser: _u,
  }) => {
    const trip = unique("Trip");
    await createCategory(page, trip);
    await openBudgets(page);
    const dialog = await openAddDialog(page);
    await dialog.getByLabel("Category").selectOption({ label: trip });
    await dialog.getByLabel("Monthly limit").fill("100");

    const other = await page.context().newPage();
    await deleteCategory(other, trip);
    await other.close();

    await dialog.getByRole("button", { name: "Create budget" }).click();
    await expect(dialog.getByRole("alert")).toHaveText(
      "This category no longer exists. Choose another one.",
    );
    // The category list was refreshed: the deleted one is no longer offered.
    await expect(
      dialog.getByLabel("Category").locator("option").filter({ hasText: trip }),
    ).toHaveCount(0);
  });

  test("a budget removed in another tab refreshes the list with a notice", async ({
    page,
    signedInUser: _u,
  }) => {
    await openBudgets(page);
    await createBudget(page, "Groceries", "100");

    const other = await openSecondTab(page);
    await row(other, "Groceries").getByRole("button", { name: "Delete" }).click();
    await other.getByRole("alertdialog").getByRole("button", { name: "Remove" }).click();
    await expect(other.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
    await other.close();

    await row(page, "Groceries").getByRole("button", { name: "Delete" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Remove" }).click();

    await expect(page.getByRole("status")).toHaveText(
      "This budget no longer exists. The list has been refreshed.",
    );
    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
  });

  test("a budget removed in another tab cannot be edited", async ({
    page,
    signedInUser: _u,
  }) => {
    await openBudgets(page);
    await createBudget(page, "Groceries", "100");

    const other = await openSecondTab(page);
    await row(other, "Groceries").getByRole("button", { name: "Delete" }).click();
    await other.getByRole("alertdialog").getByRole("button", { name: "Remove" }).click();
    await expect(other.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
    await other.close();

    await row(page, "Groceries").getByRole("button", { name: "Edit" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Monthly limit").fill("150");
    await dialog.getByRole("button", { name: "Save Changes" }).click();

    await expect(dialog).toBeHidden();
    await expect(page.getByRole("status")).toHaveText(
      "This budget no longer exists. The list has been refreshed.",
    );
    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
  });

  test("another user's budgets and spending are not visible", async ({
    page,
    browser,
    signedInUser: _u,
  }) => {
    await openBudgets(page);
    await createBudget(page, "Groceries", "100");
    await addExpense(page, { description: "Mine", amount: "60.00", category: "Groceries" });

    const otherUser = await newSignedInUser(browser);
    try {
      await otherUser.goto("/budgets");
      await expect(otherUser.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
      await expect(otherUser.getByTestId("budgets-usage")).toHaveText("0 of 3 budgets used");

      // Their own Groceries budget starts at zero spending.
      await createBudget(otherUser, "Groceries", "100");
      await expect(row(otherUser, "Groceries").getByTestId("budget-spent")).toHaveText(
        "0.00 PLN",
      );
    } finally {
      await otherUser.context().close();
    }

    await openBudgets(page);
    await expect(row(page, "Groceries").getByTestId("budget-spent")).toHaveText("60.00 PLN");
    await expect(page.getByTestId("budgets-usage")).toHaveText("1 of 3 budgets used");
  });

  test("the data export includes the user's budgets", async ({ page, signedInUser: _u }) => {
    await openBudgets(page);
    await createBudget(page, "Groceries", "500");

    // The download link in Settings, as a user would export their data.
    await page.goto("/settings");
    const downloadPromise = page.waitForEvent("download");
    await page.getByRole("link", { name: "Download my data" }).click();
    const download = await downloadPromise;
    expect(download.suggestedFilename()).toMatch(/\.zip$/);
    const path = await download.path();
    const files = unzipSync(new Uint8Array(await readFile(path)));

    const json = JSON.parse(strFromU8(files["export.json"]!)) as {
      budgets: Array<{ category_id: string | null; limit_minor: number }>;
      budgetAlerts: unknown[];
    };
    expect(json.budgets).toEqual([
      expect.objectContaining({ category_id: expect.any(String), limit_minor: 50000 }),
    ]);
    expect(json.budgetAlerts).toEqual([]);
    const csv = strFromU8(files["budgets.csv"]!);
    expect(csv).toContain("Groceries");
    expect(csv).toContain("500.00");
  });

  test("API unreachable shows an error state, and Try again recovers", async ({
    page,
    signedInUser: _u,
  }) => {
    await injectFaults(page, "GET", 1, "network");
    await openBudgets(page);

    const error = page.getByRole("alert");
    await expect(
      error.getByRole("heading", { name: "Budgets could not be loaded." }),
    ).toBeVisible();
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
    await openBudgets(page);
    await injectFaults(page, "POST", 1, "network");

    await addBudget(page, "Groceries", "100");
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByRole("alert")).toContainText(
      "The budgets service is not reachable",
    );

    // Nothing was created; submitting again reaches the API.
    await dialog.getByRole("button", { name: "Create budget" }).click();
    await expect(dialog).toBeHidden();
    await expect(row(page, "Groceries")).toBeVisible();
    await expect(page.getByTestId("budgets-usage")).toHaveText("1 of 3 budgets used");
  });

  test("one 401 is retried with a new token; two show an error", async ({
    page,
    signedInUser: _u,
  }) => {
    const calls = recordApiCalls(page);
    await injectFaults(page, "GET", 1, { status: 401, code: "unauthorized" });
    await openBudgets(page);
    await expect(page.getByRole("heading", { name: "No budgets yet" })).toBeVisible();
    expect(calls.filter((c) => c.method === "GET")).toHaveLength(2);

    // The new token is rejected too.
    await page.unrouteAll({ behavior: "wait" });
    await injectFaults(page, "GET", 2, { status: 401, code: "unauthorized" });
    await page.reload();
    await expect(page.getByRole("alert")).toContainText("Your session could not be verified.");
    // Not sent to the login page: the token endpoint itself still works.
    await expect(page).toHaveURL("/budgets");
  });

  test("a server error shows the generic message, not the API's English text", async ({
    page,
    signedInUser: _u,
  }) => {
    await injectFaults(page, "GET", 1, { status: 500, code: "internal_error" });
    await openBudgets(page);
    const error = page.getByRole("alert");
    await expect(error).toContainText("Something went wrong. Try again.");
    await expect(error).not.toContainText("injected internal_error");
  });
});
