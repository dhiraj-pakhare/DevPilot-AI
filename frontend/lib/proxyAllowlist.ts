// Explicit allowlist of permitted backend paths and HTTP methods (no arbitrary proxying).
const ALLOWED_ROUTES: Array<{ method: string; pattern: RegExp }> = [
  { method: "GET", pattern: /^health$/ },
  { method: "GET", pattern: /^llm\/health$/ },
  { method: "GET", pattern: /^llm\/providers$/ },
  { method: "GET", pattern: /^metrics$/ },
  { method: "GET", pattern: /^pull-requests$/ },
  { method: "GET", pattern: /^repositories$/ },
  { method: "POST", pattern: /^repositories\/connect$/ },
  { method: "GET", pattern: /^repositories\/\d+$/ },
  { method: "POST", pattern: /^repositories\/\d+\/index$/ },
  { method: "GET", pattern: /^repositories\/\d+\/index-status$/ },
  { method: "POST", pattern: /^repositories\/\d+\/search$/ },
  { method: "GET", pattern: /^tasks$/ },
  { method: "POST", pattern: /^tasks$/ },
  { method: "GET", pattern: /^tasks\/[A-Za-z0-9-]+$/ },
  { method: "GET", pattern: /^tasks\/[A-Za-z0-9-]+\/stream$/ },
  { method: "GET", pattern: /^tasks\/[A-Za-z0-9-]+\/changes$/ },
  { method: "GET", pattern: /^tasks\/[A-Za-z0-9-]+\/diff$/ },
  { method: "POST", pattern: /^tasks\/[A-Za-z0-9-]+\/apply$/ },
  { method: "POST", pattern: /^tasks\/[A-Za-z0-9-]+\/test$/ },
  { method: "GET", pattern: /^tasks\/[A-Za-z0-9-]+\/test-runs$/ },
  { method: "GET", pattern: /^tasks\/[A-Za-z0-9-]+\/test-runs\/[A-Za-z0-9-]+$/ },
  { method: "GET", pattern: /^tasks\/[A-Za-z0-9-]+\/debug-history$/ },
  { method: "GET", pattern: /^tasks\/[A-Za-z0-9-]+\/review$/ },
  { method: "GET", pattern: /^tasks\/[A-Za-z0-9-]+\/report$/ },
  { method: "GET", pattern: /^tasks\/[A-Za-z0-9-]+\/approval$/ },
  { method: "GET", pattern: /^tasks\/[A-Za-z0-9-]+\/pull-request$/ },
];

export function isAllowedProxyRoute(method: string, joinedPath: string): boolean {
  if (!joinedPath || joinedPath.includes("..") || joinedPath.includes("\\")) {
    return false;
  }
  const upper = method.toUpperCase();
  return ALLOWED_ROUTES.some((r) => r.method === upper && r.pattern.test(joinedPath));
}
