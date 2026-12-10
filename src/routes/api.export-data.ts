import { createFileRoute } from "@tanstack/react-router";
import { exportDataResponse } from "#/server/compliance.server";
import { resolveSessionUser } from "#/server/session";

//
// GDPR data-portability download: everything the app stores about the
// signed-in user as a zip (export.json, per-table CSVs, receipt images),
// budgets included via the Python Budgets API.
// A GET server route rather than a server function so the browser gets a
// real file download (Content-Disposition) instead of an RPC payload.
// Session-cookie authenticated; GET is exempt from the CSRF middleware but
// only ever reads the caller's own data.
export const Route = createFileRoute("/api/export-data")({
  server: {
    handlers: {
      GET: async () => {
        const user = await resolveSessionUser();
        if (!user) {
          return new Response("Unauthorized", { status: 401 });
        }

        // 503 with no zip if the Budgets API is unavailable (spec E5).
        return exportDataResponse(user.id);
      },
    },
  },
});
