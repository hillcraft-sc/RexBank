// Runs the web dashboard's own calculations (copied out of dashboard.html as they are) on the test fixture and
// writes what they give, so the Swift tests check the apps show the same numbers.
//   node apple/RexBankKit/scripts/web-expected.js
const fs = require("fs"), path = require("path");
const root = path.resolve(__dirname, "../../..");
const html = fs.readFileSync(path.join(root, "dashboard.html"), "utf8");
const fixtures = path.join(__dirname, "../Tests/RexBankKitTests/Fixtures");
const DATA = JSON.parse(fs.readFileSync(path.join(fixtures, "dashboard.json"), "utf8"));

// Each piece by its first line, up to the next blank line: the functions are taken from the page, not retyped.
const piece = (start) => {
  const i = html.indexOf(start);
  if (i < 0) throw new Error("not in dashboard.html: " + start);
  const end = html.indexOf("\n\n", i);
  return html.slice(i, end);
};
const src = [
  piece("const MONTHS = "), piece("const DEBT_GROUPS = "), piece("function monthly("), piece("function averages("),
  piece("function sumBy("), piece("function checkingLabel("), piece("const niceName = "), piece("function matchingTxns("),
].join("\n");
const state = { range: "12M", account: "all", member: "all", category: null, q: "", internal: false, min: null, max: null };
const setup = `
const nowMonth = monthKey(DATA.today);
const firstMonth = DATA.txns.reduce((m, t) => (t.d < m ? t.d : m), DATA.today).slice(0, 7);
const RANGES = [["3M", 3], ["6M", 6], ["12M", 12], ["All", null]];
const inScope = (t) => (state.account === "all" || t.a === state.account) && (state.member === "all" || t.u === state.member);
${piece("function rangeMonths(")}
${piece("function scoped(")}
const isPosted = (t) => !t.p;
`;
const run = new Function("DATA", "state", src + setup + `
  const out = {};
  for (const [range, member, account] of [["12M", "all", "all"], ["3M", "all", "all"], ["All", "Alex", "all"], ["6M", "Shared", DATA.accounts[0].id]]) {
    Object.assign(state, { range, member, account });
    const key = [range, member, account === "all" ? "all" : "first"].join("|");
    const txns = scoped().filter(isPosted);
    out[key] = {
      months: rangeMonths(),
      monthly: monthly(txns),
      categories: sumBy(txns, (t) => t.g),
      merchants: sumBy(txns, (t) => t.n).slice(0, 12).map((r) => ({ ...r, label: niceName(r.label) })),
    };
  }
  Object.assign(state, { range: "12M", member: "all", account: "all", q: "a", min: 20, max: 500, internal: false });
  out.search = matchingTxns().map((t) => t.id);
  Object.assign(state, { q: "", min: null, max: null, internal: true, category: "Food & drink" });
  out.searchCategory = matchingTxns().map((t) => t.id);
  // A split purchase: one row with its whole amount (the amount filter looks at that), or just the part in a category.
  const brief = (t) => ({ id: t.id, amt: t.amt, parts: (t.parts || []).map((p) => p.id) });
  Object.assign(state, { q: "greenfield", min: 100, max: null, internal: false, category: null });
  out.splitWhole = matchingTxns().map(brief);
  Object.assign(state, { min: null, category: "Shopping" });
  out.splitPart = matchingTxns().map(brief);
  out.labels = DATA.txns.map((t) => checkingLabel(t));
  out.niceNames = ["CITY ELECTRIC", "Trader Joe's", "AT&T WIRELESS", "AB", "BLUE-SKY/AIR CO"].map(niceName);
  return out;
`);
fs.writeFileSync(path.join(fixtures, "web-expected.json"), JSON.stringify(run(DATA, state), null, 1));
console.log("wrote", path.join(fixtures, "web-expected.json"));
