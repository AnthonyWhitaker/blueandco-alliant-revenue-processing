import { expect, test } from '@playwright/test';
import { fileURLToPath } from 'node:url';

/** Fake files in client layouts, written by scripts/seed_e2e.py (scripts/make_layout_samples.py). */
const sample = (name: string) => fileURLToPath(new URL(`./.data/${name}`, import.meta.url));
const BANK_SEARCH = sample('Bank Transaction Search 2026.10.29.xlsx');
const BANK_CSV = sample('Northwind Dental 2026.10.29 344.36 Ledger.csv');
const REPORT = sample('Lakeshore Fire Supply 2026.10.15 181.78 Ledger.xlsx');

test.describe.configure({ mode: 'serial' });

test('bank deposit files: only the supplier’s deposits are added up and allocated', async ({
  page,
}) => {
  // Admin: the supplier's rule adds up the Amount column; limit it to rows naming the payor.
  await page.goto('/admin/tier-c');
  await page.getByRole('combobox', { name: 'Supplier' }).click();
  await page.getByRole('option', { name: 'Northwind Dental' }).click();
  await expect(page.getByText('Column “Amount”, every row')).toBeVisible();
  await page.getByRole('button', { name: 'Edit extraction rule Deposit' }).click();
  await expect(page.getByLabel(/Column header/)).toHaveValue('Amount');
  await page.getByLabel(/Only rows mentioning/).fill('NORTHWIND DENTAL');
  await page.getByRole('button', { name: 'Save extraction rule' }).click();
  await expect(page.getByText('Extraction rule “Deposit” saved.')).toBeVisible();
  await expect(page.getByText('Column “Amount”, rows mentioning “NORTHWIND DENTAL”')).toBeVisible();

  // The bank's search results list three payors' deposits; only Northwind's 6,749.51 is booked.
  await page.goto('/upload');
  await page.locator('input[type="file"]').setInputFiles(BANK_SEARCH);
  await page.getByRole('combobox', { name: /Supplier/ }).click();
  await page.getByRole('option', { name: 'Northwind Dental' }).click();
  await page.getByLabel(/Date received/).fill('2026-10-29');
  await page.getByLabel(/^Timeframe/).fill('4Q26');
  await page.getByRole('button', { name: 'Process file' }).click();
  await expect(page).toHaveURL(/\/upload\?job=\d+$/);
  await expect(page.getByText('$6,749.51').first()).toBeVisible({ timeout: 20_000 });

  // The one-deposit CSV export: supplier and date come from the file name.
  await page.goto('/upload');
  await page.locator('input[type="file"]').setInputFiles(BANK_CSV);
  await expect(page.getByText('Inferred from the file name: Northwind Dental')).toBeVisible();
  await page.getByLabel(/^Timeframe/).fill('4Q26');
  await page.getByRole('button', { name: 'Process file' }).click();
  await expect(page.getByText('$344.36').first()).toBeVisible({ timeout: 20_000 });

  // Export: the deposit sits on the supplier's facility, waiting for sign-off.
  await page.getByRole('link', { name: /Export page/ }).click();
  const preview = page.getByRole('table', { name: 'Upload tab preview' });
  await expect(preview.getByRole('cell', { name: 'EC701' }).first()).toBeVisible();
  await expect(preview.getByRole('cell', { name: '$344.36' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Confirm job as complete' })).toBeVisible();
});

test('report-style sheet: the table is found under the title rows', async ({ page }) => {
  await page.goto('/upload');
  await page.locator('input[type="file"]').setInputFiles(REPORT);
  await expect(page.getByText('Inferred from the file name: Lakeshore Fire Supply')).toBeVisible();
  await page.getByLabel(/^Timeframe/).fill('3Q26');
  await page.getByRole('button', { name: 'Process file' }).click();
  await expect(page.getByText(/needs review: 1 unmatched row/)).toBeVisible({ timeout: 20_000 });

  // The customer is offered with its exact member; approving books sales x the 3% fee rate.
  await page.getByRole('link', { name: /Review page/ }).click();
  const card = page.getByRole('article', { name: 'City of Maplewood EMS' });
  await card.getByRole('button', { name: /Approve match/ }).click();
  await expect(page.getByText(/Nothing left to review for job #\d+/)).toBeVisible();
  await page.getByRole('link', { name: /Export page/ }).click();
  const preview = page.getByRole('table', { name: 'Upload tab preview' });
  await expect(preview.getByRole('cell', { name: 'EC700' }).first()).toBeVisible();
  await expect(preview.getByRole('cell', { name: '$181.78' })).toBeVisible();
  await expect(preview.getByRole('cell', { name: '2026-07-01' })).toBeVisible();
});
