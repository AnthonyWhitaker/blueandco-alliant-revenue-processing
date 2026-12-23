import {
  Alert,
  Anchor,
  Button,
  Checkbox,
  CopyButton,
  Fieldset,
  Group,
  Paper,
  Select,
  SimpleGrid,
  Stack,
  Text,
} from '@mantine/core';
import { IconAlertTriangle, IconCheck, IconCopy } from '@tabler/icons-react';
import { useState } from 'react';

import { formatCurrency, formatInteger, pluralize } from '@/lib/format';

import {
  type ColumnChoice,
  type ColumnChoices,
  type Field,
  FIELD_LABELS,
  FIELDS,
  groupSubject,
  isFeeGroup,
  tabChanged,
} from './columnChoices';

const quoted = (headers: string[]) => headers.map((h) => `“${h}”`).join(' or ');

/** The columns the supplier's files normally have, as text to send to whoever prepares them. */
function expectedColumnsText(supplierName: string, expected: ColumnChoice['expected']): string {
  const lines = FIELDS.filter((f) => expected[f]?.length).map(
    (f) => `- ${FIELD_LABELS[f]}: ${(expected[f] ?? []).join(' or ')}`,
  );
  return [`Columns expected in a ${supplierName} file:`, ...lines].join('\n');
}

interface FileColumnsProps {
  choice: ColumnChoice;
  state: ColumnChoices;
  showFileName: boolean;
  onChange: (next: ColumnChoices) => void;
}

function FileColumns({ choice, state, showFileName, onChange }: FileColumnsProps) {
  const [showMore, setShowMore] = useState(false);
  const name = choice.file_name;
  const picked = state.chosen[name] ?? {};
  const stale = tabChanged(choice, state);
  const required = new Set(choice.missing.flat());
  const optional = FIELDS.filter((f) => !required.has(f) && !(f in choice.found));
  const mapped = new Set(Object.values(choice.found));

  /** A change to what is read makes the confirmed total out of date. */
  const update = (changes: Partial<ColumnChoices>) => {
    const { [name]: _cleared, ...errors } = state.errors;
    onChange({
      ...state,
      ...changes,
      errors,
      totalCheck: null,
      totalAccepted: false,
      totalError: null,
    });
  };
  const pick = (field: Field, header: string | null) => {
    const { [field]: _previous, ...rest } = picked;
    update({ chosen: { ...state.chosen, [name]: header ? { ...rest, [field]: header } : rest } });
  };

  const fieldSelect = (field: Field, withAsterisk: boolean) => {
    const usedElsewhere = new Set(
      Object.entries(picked)
        .filter(([f]) => f !== field)
        .map(([, header]) => header),
    );
    const normally = choice.expected[field] ?? [];
    return (
      <Select
        key={field}
        label={FIELD_LABELS[field]}
        withAsterisk={withAsterisk}
        placeholder="Pick a column"
        searchable
        clearable
        description={normally.length > 0 ? `Normally ${quoted(normally)}` : undefined}
        data={choice.headers.filter((h) => !mapped.has(h) && !usedElsewhere.has(h))}
        value={picked[field] ?? null}
        onChange={(value) => {
          pick(field, value);
        }}
      />
    );
  };

  return (
    <Paper withBorder p="sm">
      <Stack gap="sm">
        {showFileName && (
          <Text size="sm" fw={600}>
            {name}
          </Text>
        )}
        {choice.sheets.length > 1 && (
          <Select
            label="Tab"
            allowDeselect={false}
            description={
              stale
                ? 'Process the file to read this tab’s columns.'
                : 'The columns below are from this tab.'
            }
            data={choice.sheets}
            value={state.tabs[name] ?? choice.sheet ?? null}
            onChange={(value) => {
              if (!value) return;
              const { [name]: _dropped, ...chosen } = state.chosen;
              update({ tabs: { ...state.tabs, [name]: value }, chosen });
            }}
          />
        )}
        {!stale && choice.headers.length === 0 && (
          <Text size="sm">No column headers were found in this file.</Text>
        )}
        {!stale &&
          choice.headers.length > 0 &&
          choice.missing.map((group) => (
            <Stack gap={4} key={group.join()}>
              {group.length > 1 && (
                <Text size="sm" fw={500}>
                  {isFeeGroup(group)
                    ? `Which column holds the fee, or the sales it is worked out from?`
                    : 'Which column identifies the facility? Pick at least one.'}
                </Text>
              )}
              <SimpleGrid cols={{ base: 1, sm: 2 }}>
                {group.map((field) => fieldSelect(field, group.length === 1))}
              </SimpleGrid>
            </Stack>
          ))}
        {!stale && choice.headers.length > 0 && optional.length > 0 && (
          <>
            <Anchor
              component="button"
              type="button"
              size="sm"
              style={{ alignSelf: 'flex-start' }}
              onClick={() => {
                setShowMore((shown) => !shown);
              }}
            >
              {showMore ? 'Hide the optional columns' : 'Match more columns (optional)'}
            </Anchor>
            {showMore && (
              <SimpleGrid cols={{ base: 1, sm: 2 }}>
                {optional.map((field) => fieldSelect(field, false))}
              </SimpleGrid>
            )}
          </>
        )}
        {state.errors[name] && (
          <Text size="sm" c="red" role="alert">
            {state.errors[name]}
          </Text>
        )}
      </Stack>
    </Paper>
  );
}

interface ColumnMatchingProps {
  state: ColumnChoices;
  /** The files of `state` that are still among the picked files. */
  files: ColumnChoice[];
  supplierName: string;
  fileCount: number;
  onChange: (next: ColumnChoices) => void;
}

/** Shown in the upload form when a file has no column for the fee or the customer (nothing was processed). */
export function ColumnMatching({
  state,
  files,
  supplierName,
  fileCount,
  onChange,
}: ColumnMatchingProps) {
  const first = files[0];
  if (!first) return null;
  const subjects = [...new Set(files.flatMap((f) => f.missing.map(groupSubject)))].join(' and ');
  const expected = first.expected;
  const hasExpected = FIELDS.some((f) => expected[f]?.length);
  const check = state.totalCheck;
  const difference =
    check && typeof check.deposit_amount === 'number'
      ? Math.abs(check.fee_total - check.deposit_amount)
      : null;

  return (
    <Fieldset legend="Match the columns">
      <Stack gap="sm">
        <Text size="sm">
          {files.length === 1 ? 'This file has' : 'These files have'} no column that {supplierName}
          ’s files normally have for {subjects}. Nothing has been processed. Pick the{' '}
          {files.length === 1 && first.missing.length === 1 ? 'column that holds it' : 'columns'},
          or remove the file and upload a corrected one.
        </Text>
        {files.map((choice) => (
          <FileColumns
            key={choice.file_name}
            choice={choice}
            state={state}
            showFileName={fileCount > 1}
            onChange={onChange}
          />
        ))}
        <Checkbox
          label={`Remember these columns for ${supplierName}’s future files`}
          description="Adds them to the supplier’s column map. Leave it off for a one-off file."
          checked={state.remember}
          onChange={(event) => {
            onChange({ ...state, remember: event.currentTarget.checked });
          }}
        />
        {hasExpected && (
          <Group gap="xs">
            <Text size="sm" c="dimmed">
              Asking the supplier for a corrected file?
            </Text>
            <CopyButton value={expectedColumnsText(supplierName, expected)}>
              {({ copied, copy }) => (
                <Button
                  size="compact-sm"
                  variant="default"
                  leftSection={copied ? <IconCheck size={14} /> : <IconCopy size={14} />}
                  onClick={copy}
                >
                  {copied ? 'Copied' : 'Copy the columns it needs'}
                </Button>
              )}
            </CopyButton>
          </Group>
        )}
        {check && (
          <Alert color="orange" icon={<IconAlertTriangle />} title="Check the fee total">
            <Stack gap="xs">
              <Text size="sm">
                Read this way, the fee adds up to {formatCurrency(check.fee_total)} over{' '}
                {formatInteger(check.row_count)} {check.row_count === 1 ? 'row' : 'rows'}.{' '}
                {difference === null
                  ? 'The file name has no deposit amount to compare it with.'
                  : `The deposit in the file name is ${formatCurrency(check.deposit_amount)}: a difference of ${formatCurrency(difference)}.`}
                {check.unreadable_amounts > 0 &&
                  ` ${pluralize(check.unreadable_amounts, 'value')} in the column ${
                    check.unreadable_amounts === 1 ? 'is not a number' : 'are not numbers'
                  } and ${check.unreadable_amounts === 1 ? 'was' : 'were'} left out.`}
              </Text>
              {difference !== null && (
                <Text size="sm">
                  A different column may hold the fee, or the file may cover more than this deposit.
                </Text>
              )}
              <Checkbox
                label={`Process with a fee total of ${formatCurrency(check.fee_total)}`}
                checked={state.totalAccepted}
                error={state.totalError}
                onChange={(event) => {
                  onChange({
                    ...state,
                    totalAccepted: event.currentTarget.checked,
                    totalError: null,
                  });
                }}
              />
            </Stack>
          </Alert>
        )}
      </Stack>
    </Fieldset>
  );
}
