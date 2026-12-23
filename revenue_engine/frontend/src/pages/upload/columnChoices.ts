/** State of the upload form's 'Match the columns' step (ColumnMatching.tsx), and what is sent from it. */
import type { Schemas } from '@/api/types';

export type ColumnChoice = Schemas['ColumnChoice'];
export type Field = Schemas['ColumnMappingInput']['canonical_field'];

/** Files the server could not read a required field from, and what was picked here for each. */
export interface ColumnChoices {
  /** The choices are for this supplier's column map; another supplier starts over. */
  supplierId: string;
  files: ColumnChoice[];
  /** By file name: the header picked for each field. */
  chosen: Record<string, Partial<Record<Field, string>>>;
  /** By file name: the tab picked in place of the one the server looked at. */
  tabs: Record<string, string>;
  /** Also add the picked columns to the supplier's column map. */
  remember: boolean;
  /** By file name. */
  errors: Record<string, string>;
  /** The fee total to confirm, once the server has read the files through the picked columns. */
  totalCheck: Schemas['FeeTotalCheck'] | null;
  totalAccepted: boolean;
  totalError: string | null;
}

export const FIELD_LABELS: Record<Field, string> = {
  fee_amount: 'Fee amount',
  sales_amount: 'Sales amount',
  customer_name: 'Facility name',
  jde_number: 'Supplier’s account number',
  entity_code_hint: 'GPO ID / entity code',
  account_id_hint: 'Salesforce Account ID',
  process_date: 'Date',
  address: 'Street address',
  city: 'City',
  state: 'State',
  zip: 'ZIP',
  product_line: 'Product line',
  contract_number: 'Contract number',
};
export const FIELDS = Object.keys(FIELD_LABELS) as Field[];

export const isFeeGroup = (group: Field[]) => group.includes('fee_amount');
/** "the fee amount", "the customer": what a group of missing fields is for. */
export const groupSubject = (group: Field[]) =>
  isFeeGroup(group)
    ? group.length === 1
      ? 'the fee amount'
      : 'the fee or sales amount'
    : 'the customer';
/** The tab a file's columns are shown for is the one picked here, if any: its columns aren't known yet. */
export const tabChanged = (choice: ColumnChoice, state: ColumnChoices) => {
  const tab = state.tabs[choice.file_name];
  return tab !== undefined && tab !== choice.sheet;
};

/** What stops the form being sent: a required column not picked yet, by file name. */
export function columnErrors(state: ColumnChoices, files: ColumnChoice[]): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const choice of files) {
    if (tabChanged(choice, state)) continue;
    const picked = state.chosen[choice.file_name] ?? {};
    const open = choice.missing.filter((group) => !group.some((f) => picked[f]));
    if (open.length > 0) {
      errors[choice.file_name] = `Pick the column for ${open.map(groupSubject).join(' and ')}`;
    }
  }
  return errors;
}

/** The `columns` form field: what was picked, for the files whose columns are known. */
export function columnsPayload(state: ColumnChoices, files: ColumnChoice[]): string | null {
  const entries = files
    .filter((choice) => !tabChanged(choice, state))
    .map((choice) => [choice.file_name, state.chosen[choice.file_name] ?? {}] as const)
    .filter(([, picked]) => Object.keys(picked).length > 0);
  return entries.length > 0 ? JSON.stringify(Object.fromEntries(entries)) : null;
}

/** A new answer from the server: picks are kept where the file still has the column. */
export function withColumnChoices(
  previous: ColumnChoices | null,
  supplierId: string,
  files: ColumnChoice[],
): ColumnChoices {
  const chosen: ColumnChoices['chosen'] = {};
  for (const choice of files) {
    const kept = Object.entries(previous?.chosen[choice.file_name] ?? {}).filter(
      ([field, header]) => choice.headers.includes(header) && !(field in choice.found),
    );
    if (kept.length > 0) chosen[choice.file_name] = Object.fromEntries(kept);
  }
  return {
    supplierId,
    files,
    chosen,
    tabs: previous?.tabs ?? {},
    remember: previous?.remember ?? false,
    errors: {},
    totalCheck: null,
    totalAccepted: false,
    totalError: null,
  };
}
