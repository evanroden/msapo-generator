# Expense coding across contracts and divisions

Expense reimbursement uses the existing JDE Excel form. Receipt review, mileage,
approval routing, and PDF handoff do not change. A contract and its charged division
do not determine the employee's Home Business Unit. Enter the employee's own code;
the existing RRH default is retained only for the legacy RRH workflow.

## Prepare private evidence

On an authorized computer, run from the repository root:

```bash
python -m scripts.inspect_expense_coding /private/overhead.xlsx /private/setup.xlsm /private/candidates.json
```

This reads only expected lookup cells. It does not execute macros, read cached
formulas, follow external links, or publish output. The new private JSON is
**not** deployment configuration. Do not commit the workbooks, the extracted rows,
a mapping containing internal codes, or their related personnel/contact details.

- **Active Jobs** supplies project/service site/job and optional travel coding.
  A row can share its job with other sites; a project without a service site
  remains a candidate, never an approved mapping. Expected lookup headers
  must match before extraction. Map project/site to the exact Expense
  account and division; confirm current status, resolve duplicates and verify
  which components of the travel reference belong in JDE columns J and K.
- **Development Jobs** is a distinct candidate list, not a fallback for active
  work. Confirm development billing before approving any job.
- **WBS** supplies area, activity and description for review. It is not a universal
  reimbursement cost-code lookup. Validate any WBS-to-reimbursement crosswalk
  separately for the correct job and division. Don't import example values, setup
  approvers, journal/vehicle entries, or hidden job-creation sheets as policy.

## Configure an authorized pilot

On an authenticated deployment whose audience is approved to view the mapped
jobs, give `EPC_EXPENSE_CODING_JSON` a private server value. Before enabling it,
have the accounting owner confirm the account/division mapping and any travel
pairs. No access permissions are inferred from the spreadsheet and the catalog
does not itself authorize users to see otherwise restricted jobs. Do not install
a private catalog on an unauthenticated deployment.

Synthetic example (not JDE policy):

```json
[
  {
    "account": "Demo Contract",
    "division": "Facilities",
    "jobs": [
      {"id": "00420001", "label": "Demo East"},
      {"id": "00420002", "label": "Demo West", "travel_type": "01DEMO", "travel_code": "0042"}
    ]
  }
]
```

The account name must be exact for existing approval routing. Here an account is a
charge context: a site, project, branch or cost center can be configured without
being present in the Sustainability site registry. If it also appears
in the legacy account registry, configured divisions replace its legacy job
choices. Every app user who can access this instance can see its configured
options; use an appropriately restricted instance until access by division exists.
Selecting a division never assigns an approver. Job IDs are text to preserve
leading zeros and internal punctuation; approval pairs are optional, offered
only for the exact job, and never applied automatically. The global PO dropdown
and approximate PO account matching are not Expense fallbacks. Existing exact
legacy job labels and explicit legacy aliases remain; ambiguous legacy accounts
require an approved catalog mapping rather than a guessed assignment. An
explicit scope with `"jobs": []` is a disabled scope: it never falls back to
legacy choices and does not disable other configured scopes.
The job-only export guard still prevents Work Order and Other/Overhead coding.

## Returning employees

After a valid report using one consistent coding choice, the employee can save
that choice for this browser. Memory uses the existing persistent data directory
and separates the employee, account, division and (legacy RRH) service year.
The exact account/division identity and current scoped job/travel configuration
are checked before recall; a change to that configuration requires fresh review.
Do not enable this on a shared browser. This is self-asserted employee identity
combined with a browser cookie, not authenticated employee identity. Legacy
employee and profile memory remain readable; ambiguous normalized coding keys
from pre-release builds are deliberately not reused. Remembered selections
remain editable. Receipt files, descriptions and amounts are not written by
this feature.

This works independently per host if `EPC_DATA_DIR` is persistent and the browser
keeps its device cookie. It does not copy private codes across Render and Azure,
across browsers, or to another user. Any cross-host or cross-device portability
requires trusted signed-in user identity and an authorized shared data store.
