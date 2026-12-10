import { createFileRoute } from "@tanstack/react-router";
import { useServerFn } from "@tanstack/react-start";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { format, parseISO } from "date-fns";
import { m } from "#/paraglide/messages";
import { EditButton, DeleteButton } from "#/components/ui/action-buttons";
import { Button } from "#/components/ui/button";
import { CategoryBadge } from "#/components/ui/category-badge";
import { Input } from "#/components/ui/input";
import { Label } from "#/components/ui/label";
import { Select, SelectItem } from "#/components/ui/select";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "#/components/ui/dialog";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "#/components/ui/alert-dialog";
import { currentLocalMonth } from "#/lib/budget-month";
import {
  createBudgetsClient,
  type Budget,
  type BudgetsClient,
  type BudgetsProblem,
} from "#/lib/budgets-client";
import {
  budgetsFailureMessage,
  budgetsProblemMessage,
} from "#/lib/budgets-errors";
import { formatMinor, parseAmountToMinor, minorToInputValue } from "#/lib/money";
import { useHydrated } from "#/lib/use-hydrated";
import { getBudgetsToken } from "#/server/budgets.functions";
import { getCategories } from "#/server/categories.functions";

//
// Budgets page. Data comes from the Python Budgets API, called directly from
// the browser (docs/contracts/browser-to-python-api.md); the token and the
// API's origin come from the getBudgetsToken server function. Category names
// and colors are joined in from getCategories.

const BUDGETS_QUERY_KEY = ["budgets"] as const;
const CATEGORIES_QUERY_KEY = ["categories"] as const;

/** `limit_minor` upper bound (spec Budget table). */
const MAX_LIMIT_MINOR = 2147483647;

type CategoryRow = Awaited<ReturnType<typeof getCategories>>[number];

export const Route = createFileRoute("/_authed/budgets")({
  component: BudgetsPage,
});

function money(minor: number): string {
  return `${formatMinor(minor)} ${m.analytics_currency()}`;
}

/** A problem document from a read, thrown so TanStack Query shows the
 * error state. Mutations return problems instead (see the handlers). */
class ProblemError extends Error {
  constructor(readonly problem: BudgetsProblem) {
    super(problem.error);
  }
}

function errorText(error: unknown): string {
  return error instanceof ProblemError
    ? budgetsProblemMessage(error.problem)
    : budgetsFailureMessage(error);
}

// --- Budget form ---

interface BudgetFormData {
  categoryId: string;
  limitMinor: number;
}

function BudgetForm({
  isOpen,
  editing,
  categoryOptions,
  error,
  submitting,
  onClose,
  onSubmit,
}: {
  isOpen: boolean;
  editing: Budget | null;
  categoryOptions: CategoryRow[];
  error: string | null;
  submitting: boolean;
  onClose: () => void;
  onSubmit: (data: BudgetFormData) => void;
}) {
  const [categoryId, setCategoryId] = useState("");
  const [limit, setLimit] = useState("");
  const [validationError, setValidationError] = useState<string | null>(null);

  useEffect(() => {
    if (!isOpen) return;
    setCategoryId(editing?.category_id ?? "");
    setLimit(editing ? String(minorToInputValue(editing.limit_minor)) : "");
    setValidationError(null);
  }, [isOpen, editing]);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!categoryId) {
      setValidationError(m.budgets_category_required());
      return;
    }
    const limitMinor = parseAmountToMinor(limit);
    if (limitMinor === null || limitMinor <= 0) {
      setValidationError(m.budgets_limit_invalid());
      return;
    }
    if (limitMinor > MAX_LIMIT_MINOR) {
      setValidationError(m.budgets_limit_too_large());
      return;
    }
    setValidationError(null);
    onSubmit({ categoryId, limitMinor });
  };

  const noCategories = !editing && categoryOptions.length === 0;

  return (
    <Dialog open={isOpen} onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>
            {editing ? m.budgets_edit_title() : m.budgets_add_title()}
          </DialogTitle>
        </DialogHeader>

        <form onSubmit={handleSubmit} className="space-y-4" noValidate>
          <div>
            <Label htmlFor="budget-category" className="mb-1">
              {m.budgets_category_label()}
            </Label>
            <Select
              id="budget-category"
              value={categoryId}
              onChange={(e) => setCategoryId(e.target.value)}
              disabled={noCategories}
            >
              <SelectItem value="">{m.budgets_category_placeholder()}</SelectItem>
              {categoryOptions.map((cat) => (
                <SelectItem key={cat.id} value={cat.id}>
                  {cat.name}
                </SelectItem>
              ))}
            </Select>
            {noCategories && (
              <p className="text-xs text-muted-foreground mt-1">
                {m.budgets_no_categories_left()}
              </p>
            )}
          </div>

          <div>
            <Label htmlFor="budget-limit" className="mb-1">
              {m.budgets_limit_label()}
            </Label>
            <Input
              id="budget-limit"
              type="text"
              inputMode="decimal"
              value={limit}
              onChange={(e) => setLimit(e.target.value)}
              placeholder="500.00"
              autoComplete="off"
            />
            <p className="text-xs text-muted-foreground mt-1">
              {m.budgets_limit_help()}
            </p>
          </div>

          {(validationError ?? error) && (
            <div className="text-destructive text-sm" role="alert">
              {validationError ?? error}
            </div>
          )}

          <DialogFooter className="pt-2">
            <Button
              type="button"
              variant="outline"
              onClick={onClose}
              disabled={submitting}
            >
              {m.cancel()}
            </Button>
            <Button type="submit" disabled={submitting || noCategories}>
              {submitting
                ? editing
                  ? m.saving()
                  : m.creating()
                : editing
                  ? m.save_changes()
                  : m.budgets_create_btn()}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

// --- Budget row ---

function BudgetItem({
  budget,
  category,
  onEdit,
  onDelete,
}: {
  budget: Budget;
  category: CategoryRow | undefined;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const label = category?.name ?? m.budgets_category_deleted();
  // Display only: the bar width is not money arithmetic.
  const ratio =
    budget.limit_minor > 0
      ? Math.min(budget.spent_minor / budget.limit_minor, 1)
      : 0;

  return (
    <li
      aria-label={label}
      className="px-3 py-3 hover:bg-accent/50 transition-colors"
    >
      <div className="flex items-center gap-3">
        <span className="flex-1 min-w-0 flex items-center gap-2">
          {category ? (
            <CategoryBadge name={category.name} color={category.color} />
          ) : (
            <span
              className="text-sm italic text-muted-foreground"
              title={m.budgets_category_deleted_hint()}
            >
              {m.budgets_category_deleted()}
            </span>
          )}
          {budget.over_budget && (
            <span className="rounded-full bg-destructive/10 text-destructive px-2 py-0.5 text-xs font-medium">
              {m.budgets_over_badge()}
            </span>
          )}
        </span>
        <span className="w-28 text-sm text-right tabular-nums" data-testid="budget-limit">
          {money(budget.limit_minor)}
        </span>
        <span className="w-28 text-sm text-right tabular-nums" data-testid="budget-spent">
          {money(budget.spent_minor)}
        </span>
        <span
          className={`w-32 text-sm text-right tabular-nums ${budget.over_budget ? "text-destructive font-medium" : "text-muted-foreground"}`}
          data-testid="budget-left"
        >
          {budget.remaining_minor < 0
            ? m.budgets_over_by({ amount: money(-budget.remaining_minor) })
            : money(budget.remaining_minor)}
        </span>
        <span className="w-32 flex justify-end gap-1">
          <EditButton onClick={onEdit} data-testid="edit-budget" />
          <DeleteButton onClick={onDelete} data-testid="delete-budget" />
        </span>
      </div>
      <div
        className="mt-2 h-1.5 rounded-full bg-muted overflow-hidden"
        aria-hidden="true"
      >
        <div
          className={`h-full rounded-full ${budget.over_budget ? "bg-destructive" : "bg-primary"}`}
          style={{ width: `${ratio * 100}%` }}
        />
      </div>
      {!category && (
        <p className="mt-1 text-xs text-muted-foreground">
          {m.budgets_category_deleted_hint()}
        </p>
      )}
    </li>
  );
}

// --- Page ---

function BudgetsPage() {
  const queryClient = useQueryClient();
  const hydrated = useHydrated();
  const getBudgetsTokenFn = useServerFn(getBudgetsToken);
  const getCategoriesFn = useServerFn(getCategories);

  // One client per page instance: it caches the token between requests.
  const [client] = useState<BudgetsClient>(() =>
    createBudgetsClient({ getAccess: () => getBudgetsTokenFn() }),
  );
  // The browser's month (spec Q1). Fixed for the page's lifetime so the
  // query key does not change under an open dialog at midnight.
  const [month] = useState(() => currentLocalMonth());
  const budgetsKey = [...BUDGETS_QUERY_KEY, month] as const;

  const budgetsQuery = useQuery({
    queryKey: budgetsKey,
    // Browser only: the API is called cross-origin with a short-lived token.
    enabled: hydrated,
    retry: false,
    queryFn: async () => {
      const result = await client.list(month);
      if ("error" in result) throw new ProblemError(result);
      return result;
    },
  });

  const { data: categories = [] } = useQuery({
    queryKey: CATEGORIES_QUERY_KEY,
    queryFn: () => getCategoriesFn(),
  });

  const invalidate = () =>
    queryClient.invalidateQueries({ queryKey: BUDGETS_QUERY_KEY });

  const createMutation = useMutation({
    mutationFn: (data: { category_id: string; limit_minor: number }) =>
      client.create(data),
    onSuccess: (result) => {
      if (!("error" in result)) void invalidate();
    },
  });
  const updateMutation = useMutation({
    mutationFn: (data: {
      id: string;
      body: { category_id?: string; limit_minor?: number };
    }) => client.update(data.id, data.body),
    onSuccess: (result) => {
      if (!("error" in result)) void invalidate();
    },
  });
  const deleteMutation = useMutation({
    mutationFn: (id: string) => client.remove(id),
    onSuccess: (result) => {
      if (!("error" in result)) void invalidate();
    },
  });

  const [isFormOpen, setIsFormOpen] = useState(false);
  const [editing, setEditing] = useState<Budget | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Budget | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [pageNotice, setPageNotice] = useState<string | null>(null);

  const list = budgetsQuery.data;
  const budgets = list?.budgets ?? [];
  const categoryById = new Map(categories.map((c) => [c.id, c]));
  const budgetedCategoryIds = new Set(
    budgets.map((b) => b.category_id).filter((id): id is string => !!id),
  );
  const categoryOptions = categories.filter(
    (c) => !budgetedCategoryIds.has(c.id) || c.id === editing?.category_id,
  );

  const closeForm = () => {
    setIsFormOpen(false);
    setEditing(null);
    setFormError(null);
  };

  /** A budget that disappeared (another tab, another device) is not a form
   * error: refresh the list and say so on the page. */
  const handleGone = (problem: BudgetsProblem): boolean => {
    if (problem.code !== "budget_not_found") return false;
    setPageNotice(budgetsProblemMessage(problem));
    void invalidate();
    return true;
  };

  const handleFormSubmit = async (data: BudgetFormData) => {
    setFormError(null);
    setPageNotice(null);
    try {
      let result;
      if (editing) {
        const body: { category_id?: string; limit_minor?: number } = {};
        if (data.limitMinor !== editing.limit_minor) {
          body.limit_minor = data.limitMinor;
        }
        if (data.categoryId !== editing.category_id) {
          body.category_id = data.categoryId;
        }
        if (Object.keys(body).length === 0) {
          closeForm();
          return;
        }
        result = await updateMutation.mutateAsync({ id: editing.id, body });
      } else {
        result = await createMutation.mutateAsync({
          category_id: data.categoryId,
          limit_minor: data.limitMinor,
        });
      }
      if ("error" in result) {
        if (handleGone(result)) {
          closeForm();
          return;
        }
        if (result.code === "category_not_found") {
          void queryClient.invalidateQueries({ queryKey: CATEGORIES_QUERY_KEY });
        }
        setFormError(budgetsProblemMessage(result));
        return;
      }
      closeForm();
    } catch (error) {
      setFormError(budgetsFailureMessage(error));
    }
  };

  const handleDeleteConfirm = async () => {
    if (!deleting) return;
    setDeleteError(null);
    setPageNotice(null);
    try {
      const result = await deleteMutation.mutateAsync(deleting.id);
      if ("error" in result) {
        if (handleGone(result)) {
          setDeleting(null);
          return;
        }
        setDeleteError(budgetsProblemMessage(result));
        return;
      }
      setDeleting(null);
    } catch (error) {
      setDeleteError(budgetsFailureMessage(error));
    }
  };

  const isLoading = !hydrated || budgetsQuery.isPending;
  const submitting = createMutation.isPending || updateMutation.isPending;

  return (
    <div className="min-h-screen">
      <header className="border-b border-line/50 bg-header-bg/80 backdrop-blur-sm">
        <div className="page-wrap py-4 flex items-center justify-between gap-4">
          <div>
            <h1 className="text-xl font-bold display-title">
              {m.budgets_title()}
            </h1>
            <p className="text-sm text-muted-foreground mt-0.5">
              {list
                ? m.budgets_period({
                    month: format(parseISO(list.period), "LLLL yyyy"),
                  })
                : m.budgets_subtitle()}
            </p>
            {list && list.max_budgets !== null && (
              <p className="text-xs text-muted-foreground mt-0.5" data-testid="budgets-usage">
                {m.budgets_usage({
                  count: budgets.length,
                  max: list.max_budgets,
                })}
              </p>
            )}
          </div>
          <Button
            onClick={() => {
              setEditing(null);
              setFormError(null);
              setPageNotice(null);
              setIsFormOpen(true);
            }}
            disabled={!list}
          >
            <svg
              className="size-4"
              fill="none"
              viewBox="0 0 24 24"
              stroke="currentColor"
              strokeWidth={2}
              aria-hidden="true"
            >
              <path strokeLinecap="round" strokeLinejoin="round" d="M12 4v16m8-8H4" />
            </svg>
            {m.budgets_add()}
          </Button>
        </div>
      </header>

      <main className="page-wrap py-8">
        {pageNotice && (
          <div
            className="mb-4 p-3 rounded-md bg-muted text-sm"
            role="status"
          >
            {pageNotice}
          </div>
        )}

        {isLoading ? (
          <div className="flex items-center justify-center py-16">
            <div className="flex flex-col items-center gap-3">
              <div className="size-6 border-2 border-primary border-t-transparent rounded-full animate-spin" />
              <span className="text-sm text-muted-foreground">
                {m.budgets_loading()}
              </span>
            </div>
          </div>
        ) : budgetsQuery.isError ? (
          <div
            className="flex flex-col items-center justify-center py-16 text-center gap-3"
            role="alert"
          >
            <h3 className="text-base font-medium">{m.budgets_load_failed()}</h3>
            <p className="text-sm text-muted-foreground max-w-sm">
              {errorText(budgetsQuery.error)}
            </p>
            <Button
              variant="outline"
              onClick={() => void budgetsQuery.refetch()}
              disabled={budgetsQuery.isFetching}
            >
              {m.budgets_retry()}
            </Button>
          </div>
        ) : budgets.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-16 text-center">
            <h3 className="text-base font-medium mb-1">
              {m.budgets_empty_title()}
            </h3>
            <p className="text-sm text-muted-foreground mb-4 max-w-sm">
              {m.budgets_empty_body()}
            </p>
          </div>
        ) : (
          <div className="island-shell rounded-xl overflow-hidden">
            <div className="flex items-center gap-3 px-3 py-2 bg-muted/40 border-b border-line/50 text-xs font-semibold text-muted-foreground uppercase tracking-wider">
              <span className="flex-1">{m.budgets_column_category()}</span>
              <span className="w-28 text-right">{m.budgets_column_limit()}</span>
              <span className="w-28 text-right">{m.budgets_column_spent()}</span>
              <span className="w-32 text-right">{m.budgets_column_left()}</span>
              <span className="w-32 text-right">{m.actions_column()}</span>
            </div>
            <ul aria-label={m.budgets_title()} className="divide-y divide-line/30">
              {budgets.map((budget) => (
                <BudgetItem
                  key={budget.id}
                  budget={budget}
                  category={
                    budget.category_id
                      ? categoryById.get(budget.category_id)
                      : undefined
                  }
                  onEdit={() => {
                    setEditing(budget);
                    setFormError(null);
                    setPageNotice(null);
                    setIsFormOpen(true);
                  }}
                  onDelete={() => {
                    setDeleting(budget);
                    setDeleteError(null);
                    setPageNotice(null);
                  }}
                />
              ))}
            </ul>
          </div>
        )}
      </main>

      <BudgetForm
        isOpen={isFormOpen}
        editing={editing}
        categoryOptions={categoryOptions}
        error={formError}
        submitting={submitting}
        onClose={closeForm}
        onSubmit={(data) => void handleFormSubmit(data)}
      />

      <AlertDialog
        open={!!deleting}
        onOpenChange={(open) => !open && setDeleting(null)}
      >
        <AlertDialogContent className="sm:max-w-sm">
          <AlertDialogHeader>
            <AlertDialogTitle>{m.budgets_delete_title()}</AlertDialogTitle>
            <AlertDialogDescription>
              {m.budgets_delete_confirm()}
            </AlertDialogDescription>
          </AlertDialogHeader>
          {deleteError && (
            <div
              className="text-destructive text-sm p-3 rounded-md bg-destructive/10"
              role="alert"
            >
              {deleteError}
            </div>
          )}
          <AlertDialogFooter>
            <AlertDialogCancel onClick={() => setDeleting(null)}>
              {m.cancel()}
            </AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              onClick={(e) => {
                // Keep the dialog open until the API answers, so an error
                // can be shown in it.
                e.preventDefault();
                void handleDeleteConfirm();
              }}
              disabled={deleteMutation.isPending}
            >
              {m.budgets_remove()}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
