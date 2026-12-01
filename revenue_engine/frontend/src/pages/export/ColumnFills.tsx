import {
  Alert,
  Anchor,
  Button,
  Group,
  Paper,
  SimpleGrid,
  Stack,
  Text,
  TextInput,
  Title,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { IconAlertTriangle } from '@tabler/icons-react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';

import { api, unwrap } from '@/api/client';
import type { Schemas } from '@/api/types';
import { formatInteger } from '@/lib/format';
import { jobPreviewQuery, type Job } from '@/queries/jobs';
import { queryKeys } from '@/queries/keys';

type Fills = Schemas['UploadColumnFills'];
type FillField = keyof Fills;
type Values = Record<FillField, string>;

interface FillColumn {
  field: FillField;
  /** The column's title in the Upload tab. */
  title: string;
  kind: 'text' | 'date' | 'number' | 'timeframe';
}

/** Same columns as engine.exporter.FILL_COLUMNS, in Upload tab order. */
const FILL_COLUMNS: FillColumn[] = [
  { field: 'contract_id', title: 'Contract ID', kind: 'text' },
  { field: 'payment_id', title: 'Payment ID', kind: 'text' },
  { field: 'earned_period', title: 'Earned Period', kind: 'date' },
  { field: 'pmt_for_time_frame', title: 'Pmt For (Time Frame)', kind: 'timeframe' },
  { field: 'date_received', title: 'Date Received', kind: 'date' },
  { field: 'comments', title: 'Comments', kind: 'text' },
  { field: 'date_refunded', title: 'Date Refunded', kind: 'date' },
  { field: 'rebate_retained', title: 'Rebate Retained', kind: 'text' },
  { field: 'amount_retained', title: 'Amount Retained', kind: 'number' },
  { field: 'retained_reason', title: 'Retained Reason', kind: 'text' },
];

const TIMEFRAME = /^[1-4]Q\d{2}$/i;

const toValues = (fills: Fills | undefined): Values =>
  Object.fromEntries(
    FILL_COLUMNS.map(({ field }) => {
      const saved = fills?.[field];
      return [field, saved === null || saved === undefined ? '' : String(saved)];
    }),
  ) as Values;

function validate(column: FillColumn, value: string): string | null {
  if (value === '') return null;
  if (column.kind === 'timeframe' && !TIMEFRAME.test(value)) {
    return 'Use XQYY: quarter and 2-digit year, e.g. 1Q26';
  }
  if (column.kind === 'number' && !Number.isFinite(Number(value))) return 'Enter a number';
  return null;
}

function toFills(values: Values): Fills {
  const fills: Record<string, string | number> = {};
  for (const column of FILL_COLUMNS) {
    const value = values[column.field].trim();
    if (value !== '') fills[column.field] = column.kind === 'number' ? Number(value) : value;
  }
  return fills;
}

/** "Blank in 3 of 12 rows.", or where the saved value goes: "Saved value fills 3 of 12 rows." */
function blankRows(blank: number, rows: number, filled: boolean): string {
  const where =
    blank === rows
      ? `all ${formatInteger(rows)} rows`
      : `${formatInteger(blank)} of ${formatInteger(rows)} rows`;
  return filled ? `Saved value fills ${where}.` : `Blank in ${where}.`;
}

/** What the job already knows for a column, offered as a one-click value. */
function suggestion(job: Job, field: FillField): string | null {
  if (field === 'payment_id') return job.payment_id;
  if (field === 'date_received') return job.date_received;
  if (field === 'pmt_for_time_frame') return job.timeframe;
  return null;
}

/**
 * One value per Upload column, written to every cell of that column that would otherwise be
 * blank. Only columns that have blank cells (or a saved value) are offered. Saving also writes
 * a new version of the output files, so the next download has the values.
 */
export function ColumnFills({ job }: { job: Job }) {
  const queryClient = useQueryClient();
  const preview = useQuery(jobPreviewQuery(job.id));
  const [values, setValues] = useState<Values>(() => toValues(job.column_fills));
  const [saved, setSaved] = useState<Values>(values);

  const save = useMutation({
    mutationFn: async (fills: Fills) => {
      const updated = await unwrap(
        api.PATCH('/api/jobs/{job_id}', {
          params: { path: { job_id: job.id } },
          body: { column_fills: fills },
        }),
      );
      // The files already written keep their blanks: write a new version with the values.
      await unwrap(
        api.POST('/api/jobs/{job_id}/outputs', { params: { path: { job_id: job.id } } }),
      );
      return updated;
    },
    onSuccess: (updated) => {
      queryClient.setQueryData(queryKeys.jobs.detail(updated.id), updated);
      const next = toValues(updated.column_fills);
      setValues(next);
      setSaved(next);
      notifications.show({
        color: 'green',
        message: 'Values saved. A new version of the output files has them.',
      });
    },
    // Also after a failure: the values may have been saved before writing the files failed.
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.jobs.detail(job.id) }),
        queryClient.invalidateQueries({ queryKey: queryKeys.jobs.preview(job.id) }),
        queryClient.invalidateQueries({ queryKey: queryKeys.jobs.outputs(job.id) }),
      ]),
  });

  const rows = preview.data?.upload.length ?? 0;
  const blanks = preview.data?.upload_blanks ?? {};
  const columns = FILL_COLUMNS.filter(
    ({ field }) => (blanks[field] ?? 0) > 0 || saved[field] !== '',
  );
  if (rows === 0 || columns.length === 0) return null;

  const errors = Object.fromEntries(
    columns.map((c) => [c.field, validate(c, values[c.field].trim())]),
  );
  const dirty = FILL_COLUMNS.some(({ field }) => values[field].trim() !== saved[field]);
  const invalid = Object.values(errors).some(Boolean);

  return (
    <Stack gap="sm">
      <Title order={2}>Fill in empty columns</Title>
      <Paper p="md">
        <form
          aria-label="Fill in empty columns"
          onSubmit={(e) => {
            e.preventDefault();
            if (dirty && !invalid) save.mutate(toFills(values));
          }}
        >
          <Stack gap="sm">
            <Text size="sm" c="dimmed">
              These Upload columns have blank cells. Enter a value to write it to every blank cell
              of that column. Cells that already have a value are not changed. Clear a value to
              leave the column blank again.
            </Text>
            <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }}>
              {columns.map((column) => {
                const blank = blanks[column.field] ?? 0;
                const suggested = suggestion(job, column.field);
                return (
                  <TextInput
                    key={column.field}
                    label={column.title}
                    type={column.kind === 'date' ? 'date' : 'text'}
                    inputMode={column.kind === 'number' ? 'decimal' : undefined}
                    placeholder={column.kind === 'timeframe' ? 'e.g. 1Q26' : undefined}
                    description={
                      <>
                        {blankRows(blank, rows, saved[column.field] !== '')}
                        {suggested && values[column.field] === '' && (
                          <>
                            {' '}
                            <Anchor
                              component="button"
                              type="button"
                              inherit
                              onClick={() => {
                                setValues((v) => ({ ...v, [column.field]: suggested }));
                              }}
                            >
                              Use {suggested}
                            </Anchor>
                          </>
                        )}
                      </>
                    }
                    value={values[column.field]}
                    onChange={(e) => {
                      const value = e.currentTarget.value;
                      setValues((v) => ({ ...v, [column.field]: value }));
                    }}
                    error={errors[column.field]}
                  />
                );
              })}
            </SimpleGrid>
            {save.error && (
              <Alert color="red" icon={<IconAlertTriangle />} title="Couldn't save the values">
                {save.error.message}
              </Alert>
            )}
            <Group>
              <Button type="submit" disabled={!dirty || invalid} loading={save.isPending}>
                Save and write new version
              </Button>
              <Text size="sm" c="dimmed">
                Saves the values and writes a new version of the output files with them. Earlier
                versions are kept.
              </Text>
            </Group>
          </Stack>
        </form>
      </Paper>
    </Stack>
  );
}
