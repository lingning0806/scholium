export interface DiffToken {
  kind: "same" | "del" | "ins";
  text: string;
}

const MAX_LCS_CELLS = 220000;

function tokenize(str: string, coarse: boolean): string[] {
  if (!str) return [];
  const pattern = coarse
    ? /[^，。；：！？、\s]+[，。；：！？、\s]*|\s+|[\s\S]/g
    : /[A-Za-zÀ-ÖØ-öø-ÿ0-9]+|\s+|[\s\S]/g;
  return str.match(pattern) ?? [];
}

/**
 * Compute character/word-level LCS diff tokens between two passages.
 * Returns pure structured token lists (safe for direct React rendering without HTML injection).
 */
export function buildDiffTokens(
  oldStr: string,
  newStr: string
): { oldParts: DiffToken[]; newParts: DiffToken[] } {
  const aRaw = String(oldStr || "");
  const bRaw = String(newStr || "");
  if (!aRaw && !bRaw) return { oldParts: [], newParts: [] };
  if (!aRaw) return { oldParts: [], newParts: [{ kind: "ins", text: bRaw }] };
  if (!bRaw) return { oldParts: [{ kind: "del", text: aRaw }], newParts: [] };
  if (aRaw === bRaw) {
    return {
      oldParts: [{ kind: "same", text: aRaw }],
      newParts: [{ kind: "same", text: bRaw }],
    };
  }

  let a = tokenize(aRaw, false);
  let b = tokenize(bRaw, false);
  if (a.length * b.length > MAX_LCS_CELLS) {
    a = tokenize(aRaw, true);
    b = tokenize(bRaw, true);
  }
  if (a.length * b.length > MAX_LCS_CELLS) {
    return {
      oldParts: [{ kind: "del", text: aRaw }],
      newParts: [{ kind: "ins", text: bRaw }],
    };
  }

  const n = a.length;
  const m = b.length;
  const w = m + 1;
  const dp = new Int32Array((n + 1) * w);
  for (let i = n - 1; i >= 0; i -= 1) {
    const row = i * w;
    const nextRow = (i + 1) * w;
    for (let j = m - 1; j >= 0; j -= 1) {
      dp[row + j] =
        a[i] === b[j]
          ? dp[nextRow + j + 1] + 1
          : dp[nextRow + j] >= dp[row + j + 1]
            ? dp[nextRow + j]
            : dp[row + j + 1];
    }
  }

  const oldParts: DiffToken[] = [];
  const newParts: DiffToken[] = [];
  const pushToken = (list: DiffToken[], kind: DiffToken["kind"], chunk: string) => {
    if (!chunk) return;
    const last = list[list.length - 1];
    if (last && last.kind === kind) {
      last.text += chunk;
    } else {
      list.push({ kind, text: chunk });
    }
  };

  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      pushToken(oldParts, "same", a[i]);
      pushToken(newParts, "same", b[j]);
      i += 1;
      j += 1;
    } else if (dp[(i + 1) * w + j] >= dp[i * w + (j + 1)]) {
      pushToken(oldParts, "del", a[i]);
      i += 1;
    } else {
      pushToken(newParts, "ins", b[j]);
      j += 1;
    }
  }
  while (i < n) {
    pushToken(oldParts, "del", a[i]);
    i += 1;
  }
  while (j < m) {
    pushToken(newParts, "ins", b[j]);
    j += 1;
  }

  return { oldParts, newParts };
}
