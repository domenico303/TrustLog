export async function fetchDashboard({ signal, fetchImpl = globalThis.fetch } = {}) {
    const response = await fetchImpl("/api/v3/admin/dashboard", {
        method: "GET",
        credentials: "same-origin",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal,
    });

    if (!response.ok) {
        const error = new Error(`Dashboard request failed: HTTP ${response.status}`);
        error.status = response.status;
        throw error;
    }

    const summary = await response.json();
    if (
        summary === null ||
        typeof summary !== "object" ||
        typeof summary.acquisition_open !== "boolean" ||
        typeof summary.updated_at !== "string" ||
        !Array.isArray(summary.recent_blocks) ||
        !Array.isArray(summary.incidents)
    ) {
        throw new Error("Invalid dashboard response");
    }
    return summary;
}
