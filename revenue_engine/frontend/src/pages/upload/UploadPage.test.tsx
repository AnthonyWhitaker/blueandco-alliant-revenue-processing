import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { extractionRule, job, meta, supplier } from '@/test/fixtures';
import { json, renderRoute, stubFetch } from '@/test/render';

afterEach(() => {
  vi.unstubAllGlobals();
});

const file = (name: string) => new File([`a,b\n1,${name}`], name, { type: 'text/csv' });
/** The test fetch layer drops multipart file names, so files are told apart by content. */
const sentFiles = (form: FormData | null) =>
  Promise.all((form?.getAll('files') as Blob[]).map((f) => f.text()));
const fileInput = () => {
  const input = document.querySelector('input[type="file"]');
  if (!(input instanceof HTMLInputElement)) throw new Error('No file input');
  return input;
};
const suppliers = [supplier(), supplier({ id: 2, name: 'Beta Pharma', contract_id: 'C-200' })];

describe('Upload page', () => {
  it('fills supplier and date from the file name, processes, and follows the job', async () => {
    let form: FormData | null = null;
    let polls = 0;
    const fetchMock = stubFetch({
      'GET /api/suppliers': () => json(suppliers),
      'GET /api/meta': () => json(meta),
      'GET /api/jobs': () => json([]),
      'GET /api/file-name-inference': () =>
        json({
          file_name: 'Beta 2026-03-01.csv',
          supplier_profile_id: 2,
          supplier_name: 'Beta Pharma',
          date_received: '2026-03-01',
          deposit_amount: null,
        }),
      'POST /api/jobs': async (request) => {
        form = await request.formData();
        return json(job({ status: 'uploaded' }), 202);
      },
      'GET /api/jobs/42': () => {
        polls += 1;
        return json(
          polls < 2
            ? job({ status: 'processing' })
            : job({ status: 'needs_review', unmatched_count: 3, pending_review_count: 3 }),
        );
      },
    });
    const user = userEvent.setup();
    const { router } = await renderRoute('/upload');

    await user.upload(fileInput(), file('Beta 2026-03-01.csv'));
    expect(await screen.findByText('Inferred from the file name: Beta Pharma')).toBeInTheDocument();
    expect(screen.getByLabelText(/Date received/)).toHaveValue('2026-03-01');
    expect(screen.getByText('C-200')).toBeInTheDocument();

    await user.type(screen.getByLabelText(/Payment ID override/), ' PAY-7 ');
    await user.type(screen.getByLabelText(/^Timeframe/), '3Q26');
    await user.click(screen.getByRole('button', { name: 'Process file' }));

    await waitFor(() => {
      expect(router.state.location.search).toBe('?job=42');
    });
    expect(await screen.findByText(/Processing job #42/)).toBeInTheDocument();
    expect(
      await screen.findByText(/needs review: 3 unmatched rows/, {}, { timeout: 4000 }),
    ).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Review page/ })).toHaveAttribute(
      'href',
      '/review?job=42',
    );

    const sent = form as FormData | null;
    expect(sent?.get('supplier_profile_id')).toBe('2');
    expect(sent?.get('date_received')).toBe('2026-03-01');
    expect(sent?.get('manual_payment_id')).toBe('PAY-7');
    expect(sent?.get('timeframe')).toBe('3Q26');
    expect(await sentFiles(sent)).toEqual(['a,b\n1,Beta 2026-03-01.csv']);

    const inferenceCall = fetchMock.mock.calls.find(
      ([r]) => new URL(r.url).pathname === '/api/file-name-inference',
    );
    expect(new URL(inferenceCall?.[0].url ?? '').searchParams.get('file_name')).toBe(
      'Beta 2026-03-01.csv',
    );
    // Recent jobs are refetched once the job has finished.
    await waitFor(() => {
      expect(
        fetchMock.mock.calls.filter(([r]) => new URL(r.url).pathname === '/api/jobs').length,
      ).toBeGreaterThanOrEqual(2);
    });
  });

  it('asks for supplier and date when the file name says nothing', async () => {
    const posted = vi.fn();
    stubFetch({
      'GET /api/suppliers': () => json(suppliers),
      'GET /api/meta': () => json(meta),
      'GET /api/jobs': () => json([]),
      'GET /api/file-name-inference': () =>
        json({
          file_name: 'export.csv',
          supplier_profile_id: null,
          supplier_name: null,
          date_received: null,
          deposit_amount: null,
        }),
      'POST /api/jobs': () => {
        posted();
        return json(job(), 202);
      },
    });
    const user = userEvent.setup();
    await renderRoute('/upload');

    await user.upload(fileInput(), file('export.csv'));
    expect(
      await screen.findByText(/Could not infer the supplier from the file name/),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Process file' }));
    expect(await screen.findByText('Pick the supplier')).toBeInTheDocument();
    expect(screen.getByText('Enter the date received')).toBeInTheDocument();
    expect(screen.getByText('Enter the quarter this payment represents')).toBeInTheDocument();
    expect(posted).not.toHaveBeenCalled();
  });

  it('combines several files for one month into one job', async () => {
    let form: FormData | null = null;
    stubFetch({
      'GET /api/suppliers': () => json(suppliers),
      'GET /api/meta': () => json(meta),
      'GET /api/jobs': () => json([]),
      'GET /api/file-name-inference': () =>
        json({
          file_name: 'Beta 2026-03-01 part 1.csv',
          supplier_profile_id: 2,
          supplier_name: 'Beta Pharma',
          date_received: '2026-03-01',
          deposit_amount: null,
        }),
      'POST /api/jobs': async (request) => {
        form = await request.formData();
        return json(job({ status: 'uploaded', file_count: 3 }), 202);
      },
      'GET /api/jobs/42': () => json(job({ file_count: 3, row_count: 120000 })),
    });
    const user = userEvent.setup();
    await renderRoute('/upload');

    await user.upload(fileInput(), [file('Beta 2026-03-01 part 1.csv'), file('part 2.csv')]);
    expect(await screen.findByText('Inferred from the file name: Beta Pharma')).toBeInTheDocument();
    await user.upload(fileInput(), file('part 3.csv'));
    expect(screen.getByText('File 3 of 3 · 0 KB')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Remove part 2.csv' }));
    await user.upload(fileInput(), file('part 2.csv'));
    await user.type(screen.getByLabelText(/^Timeframe/), '1Q26');
    await user.click(screen.getByRole('button', { name: 'Combine and process 3 files' }));

    expect(await screen.findByText('Total rows (3 files)')).toBeInTheDocument();
    const sent = form as FormData | null;
    expect(await sentFiles(sent)).toEqual([
      'a,b\n1,Beta 2026-03-01 part 1.csv',
      'a,b\n1,part 3.csv',
      'a,b\n1,part 2.csv',
    ]);
  });

  it('asks which tab to process when several fit, then sends the choice', async () => {
    const forms: FormData[] = [];
    stubFetch({
      'GET /api/suppliers': () => json(suppliers),
      'GET /api/meta': () => json(meta),
      'GET /api/jobs': () => json([]),
      'GET /api/file-name-inference': () =>
        json({
          file_name: 'Beta 2026-03-01.xlsx',
          supplier_profile_id: 2,
          supplier_name: 'Beta Pharma',
          date_received: '2026-03-01',
          deposit_amount: null,
        }),
      'POST /api/jobs': async (request) => {
        forms.push(await request.formData());
        if (forms.length > 1) return json(job({ status: 'uploaded' }), 202);
        return json(
          {
            title: 'Unprocessable Content',
            status: 422,
            detail: "More than one tab holds the supplier's columns ('Jan', 'Feb').",
            sheet_choices: [
              {
                file_name: 'Beta 2026-03-01.xlsx',
                sheets: ['Cover', 'Jan', 'Feb'],
                candidates: ['Jan', 'Feb'],
              },
            ],
          },
          422,
        );
      },
      'GET /api/jobs/42': () => json(job()),
    });
    const user = userEvent.setup();
    const { router } = await renderRoute('/upload');

    await user.upload(fileInput(), file('Beta 2026-03-01.xlsx'));
    await user.type(await screen.findByLabelText(/^Timeframe/), '1Q26');
    await user.click(screen.getByRole('button', { name: 'Process file' }));

    expect(await screen.findByText(/Choose the tab to process\./)).toBeInTheDocument();
    expect(screen.queryByText("Couldn't start processing")).not.toBeInTheDocument();
    expect(forms[0]?.get('sheets')).toBeNull();

    // Nothing is sent again until a tab is picked.
    await user.click(screen.getByRole('button', { name: 'Process file' }));
    expect(await screen.findByText('Choose the tab to process')).toBeInTheDocument();
    expect(forms).toHaveLength(1);

    await user.click(screen.getByRole('combobox', { name: /^Tab/ }));
    await user.click(await screen.findByRole('option', { name: 'Feb' }));
    await user.click(screen.getByRole('button', { name: 'Process file' }));
    await waitFor(() => {
      expect(router.state.location.search).toBe('?job=42');
    });
    expect(forms[1]?.get('sheets')).toBe('{"Beta 2026-03-01.xlsx":"Feb"}');
  });

  describe('a file whose columns the supplier’s column map does not cover', () => {
    const fileName = 'Beta 2026-03-01 45.00.xlsx';
    const columnChoice = {
      file_name: fileName,
      sheet: 'Detail',
      sheets: ['Detail'],
      headers: ['Facility Name', 'Sales', 'Admin Fee', 'Shareback Amount'],
      found: { customer_name: 'Facility Name', sales_amount: 'Sales' },
      missing: [['fee_amount']],
      expected: { fee_amount: ['Fee Share'], customer_name: ['Facility Name'] },
    };
    const problem = (extra: object) =>
      json({ title: 'Unprocessable Content', status: 422, detail: 'Not shown.', ...extra }, 422);
    /** Answers each POST /api/jobs in turn; the forms sent are collected. */
    const stub = (answers: (() => Response)[]) => {
      const forms: FormData[] = [];
      stubFetch({
        'GET /api/suppliers': () => json(suppliers),
        'GET /api/meta': () => json(meta),
        'GET /api/jobs': () => json([]),
        'GET /api/file-name-inference': () =>
          json({
            file_name: fileName,
            supplier_profile_id: 2,
            supplier_name: 'Beta Pharma',
            date_received: '2026-03-01',
            deposit_amount: 45,
          }),
        'POST /api/jobs': async (request) => {
          forms.push(await request.formData());
          const answer = answers[forms.length - 1];
          if (!answer) throw new Error('Unexpected upload');
          return answer();
        },
        'GET /api/jobs/42': () => json(job()),
      });
      return forms;
    };
    const start = async () => {
      const user = userEvent.setup();
      const rendered = await renderRoute('/upload');
      await user.upload(fileInput(), file(fileName));
      await user.type(await screen.findByLabelText(/^Timeframe/), '1Q26');
      await user.click(screen.getByRole('button', { name: 'Process file' }));
      return { user, router: rendered.router };
    };
    const pick = async (
      user: ReturnType<typeof userEvent.setup>,
      label: RegExp,
      option: string,
    ) => {
      await user.click(screen.getByRole('combobox', { name: label }));
      await user.click(await screen.findByRole('option', { name: option }));
    };

    it('asks to match the columns instead of failing, then sends the choice', async () => {
      const forms = stub([
        () => problem({ column_choices: [columnChoice] }),
        () => json(job({ status: 'uploaded' }), 202),
      ]);
      const { user, router } = await start();

      expect(await screen.findByText(/Nothing has been processed\./)).toBeInTheDocument();
      expect(
        screen.getByText(/no column that Beta Pharma’s files normally have for the fee amount/),
      ).toBeInTheDocument();
      expect(screen.getByText('Normally “Fee Share”')).toBeInTheDocument();
      expect(screen.queryByText("Couldn't start processing")).not.toBeInTheDocument();
      expect(forms[0]?.get('columns')).toBeNull();

      // Nothing is sent again until the fee column is picked.
      await user.click(screen.getByRole('button', { name: 'Process file' }));
      expect(await screen.findByText('Pick the column for the fee amount')).toBeInTheDocument();
      expect(forms).toHaveLength(1);

      // Columns the supplier's map already reads are not offered.
      await user.click(screen.getByRole('combobox', { name: /^Fee amount/ }));
      expect(await screen.findByRole('option', { name: 'Admin Fee' })).toBeInTheDocument();
      expect(screen.queryByRole('option', { name: 'Sales' })).not.toBeInTheDocument();
      await user.click(screen.getByRole('option', { name: 'Shareback Amount' }));
      await user.click(
        screen.getByRole('checkbox', { name: /Remember these columns for Beta Pharma/ }),
      );
      await user.click(screen.getByRole('button', { name: 'Process file' }));
      await waitFor(() => {
        expect(router.state.location.search).toBe('?job=42');
      });
      expect(forms[1]?.get('columns')).toBe(`{"${fileName}":{"fee_amount":"Shareback Amount"}}`);
      expect(forms[1]?.get('remember_columns')).toBe('true');
      expect(forms[1]?.get('confirmed_fee_total')).toBeNull();
    });

    it('shows a fee total that is not the deposit and asks before processing it', async () => {
      const totalCheck = { fee_total: 90, deposit_amount: 45, row_count: 2, unreadable_amounts: 0 };
      const forms = stub([
        () => problem({ column_choices: [columnChoice] }),
        () => problem({ fee_total_check: totalCheck }),
        () => problem({ fee_total_check: totalCheck }),
        () => json(job({ status: 'uploaded' }), 202),
      ]);
      const { user, router } = await start();
      await screen.findByText(/Nothing has been processed\./);
      await pick(user, /^Fee amount/, 'Admin Fee');
      await user.click(screen.getByRole('button', { name: 'Process file' }));

      expect(await screen.findByText('Check the fee total')).toBeInTheDocument();
      expect(
        screen.getByText(
          /the fee adds up to \$90\.00 over 2 rows\. The deposit in the file name is \$45\.00: a difference of \$45\.00\./,
        ),
      ).toBeInTheDocument();
      expect(forms[1]?.get('remember_columns')).toBe('false');

      // Not sent again until the total is accepted ...
      await user.click(screen.getByRole('button', { name: 'Process file' }));
      expect(
        await screen.findByText('Tick this to process the file with this total'),
      ).toBeInTheDocument();
      expect(forms).toHaveLength(2);

      // ... and picking another column drops the total that was shown.
      await pick(user, /^Fee amount/, 'Shareback Amount');
      expect(screen.queryByText('Check the fee total')).not.toBeInTheDocument();
      await pick(user, /^Fee amount/, 'Admin Fee');
      await user.click(screen.getByRole('button', { name: 'Process file' }));
      await user.click(
        await screen.findByRole('checkbox', { name: 'Process with a fee total of $90.00' }),
      );
      await user.click(screen.getByRole('button', { name: 'Process file' }));
      await waitFor(() => {
        expect(router.state.location.search).toBe('?job=42');
      });
      expect(forms[2]?.get('confirmed_fee_total')).toBeNull();
      expect(forms[3]?.get('confirmed_fee_total')).toBe('90');
      expect(forms[3]?.get('columns')).toBe(`{"${fileName}":{"fee_amount":"Admin Fee"}}`);
    });

    it('reads another tab when one is picked, and needs the customer when nothing matched', async () => {
      const nothing = {
        ...columnChoice,
        sheets: ['Detail', 'Orders'],
        headers: ['Order Number', 'Rebate'],
        found: {},
        missing: [
          ['fee_amount'],
          ['customer_name', 'jde_number', 'entity_code_hint', 'account_id_hint'],
        ],
      };
      const orders = { ...nothing, sheet: 'Orders', headers: ['Customer Facility', 'Rebate'] };
      const forms = stub([
        () => problem({ column_choices: [nothing] }),
        () => problem({ column_choices: [orders] }),
        () => json(job({ status: 'uploaded' }), 202),
      ]);
      const { user, router } = await start();
      expect(
        await screen.findByText('Which column identifies the facility? Pick at least one.'),
      ).toBeInTheDocument();
      await pick(user, /^Fee amount/, 'Rebate');

      // Another tab: its columns are not known until the file is sent again.
      await pick(user, /^Tab/, 'Orders');
      expect(screen.queryByRole('combobox', { name: /^Fee amount/ })).not.toBeInTheDocument();
      await user.click(screen.getByRole('button', { name: 'Process file' }));
      await waitFor(() => {
        expect(forms).toHaveLength(2);
      });
      expect(forms[1]?.get('sheets')).toBe(`{"${fileName}":"Orders"}`);
      expect(forms[1]?.get('columns')).toBeNull();

      await pick(user, /^Fee amount/, 'Rebate');
      await user.click(screen.getByRole('button', { name: 'Process file' }));
      expect(await screen.findByText('Pick the column for the customer')).toBeInTheDocument();
      await pick(user, /^Facility name/, 'Customer Facility');
      await user.click(screen.getByRole('button', { name: 'Process file' }));
      await waitFor(() => {
        expect(router.state.location.search).toBe('?job=42');
      });
      expect(forms[2]?.get('sheets')).toBe(`{"${fileName}":"Orders"}`);
      expect(forms[2]?.get('columns')).toBe(
        `{"${fileName}":{"fee_amount":"Rebate","customer_name":"Customer Facility"}}`,
      );
    });
  });

  it('allows one file per job for a Tier C supplier', async () => {
    const pivot = supplier({ id: 3, name: 'Pivot Co', job_type: 'pivot_allocation' });
    stubFetch({
      'GET /api/suppliers': () => json([pivot]),
      'GET /api/meta': () => json(meta),
      'GET /api/jobs': () => json([]),
      'GET /api/suppliers/3/extraction-rules': () => json([extractionRule({ id: 1 })]),
      'GET /api/file-name-inference': () =>
        json({
          file_name: 'Pivot Co 2026-03-01.xlsx',
          supplier_profile_id: 3,
          supplier_name: 'Pivot Co',
          date_received: '2026-03-01',
          deposit_amount: null,
        }),
    });
    const user = userEvent.setup();
    await renderRoute('/upload');
    await user.upload(fileInput(), [file('Pivot Co 2026-03-01.xlsx'), file('b.xlsx')]);
    expect(await screen.findByText(/takes one file per job/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Combine and process 2 files' })).toBeDisabled();
  });

  it('asks for the confirmed total of a Tier C manual-entry rule and sends it', async () => {
    let form: FormData | null = null;
    const pivot = supplier({ id: 3, name: 'Pivot Co', job_type: 'pivot_allocation' });
    stubFetch({
      'GET /api/suppliers': () => json([pivot]),
      'GET /api/meta': () => json(meta),
      'GET /api/jobs': () => json([]),
      'GET /api/suppliers/3/extraction-rules': () =>
        json([
          extractionRule({ id: 1, rule_name: 'Gross' }),
          extractionRule({
            id: 2,
            rule_name: 'Rebate',
            extraction_method: 'manual_entry',
            cell_address: null,
            is_sales_amount: false,
          }),
        ]),
      'GET /api/file-name-inference': () =>
        json({
          file_name: 'Pivot Co 2026-03-01.xlsx',
          supplier_profile_id: 3,
          supplier_name: 'Pivot Co',
          date_received: '2026-03-01',
          deposit_amount: null,
        }),
      'POST /api/jobs': async (request) => {
        form = await request.formData();
        return json(job({ status: 'uploaded' }), 202);
      },
      'GET /api/jobs/42': () =>
        json(job({ job_type: 'pivot_allocation', manual_totals: { Rebate: 1500.25 } })),
    });
    const user = userEvent.setup();
    await renderRoute('/upload');

    await user.upload(fileInput(), file('Pivot Co 2026-03-01.xlsx'));
    const rebate = await screen.findByLabelText(/^Rebate/);
    // Only manual_entry rules get a box.
    expect(screen.queryByLabelText(/^Gross/)).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Process file' }));
    expect(await screen.findByText('Enter the confirmed total for Rebate')).toBeInTheDocument();
    expect(form).toBeNull();

    await user.type(rebate, '1500.25');
    await user.type(screen.getByLabelText(/^Timeframe/), '1Q26');
    await user.click(screen.getByRole('button', { name: 'Process file' }));
    expect(
      await screen.findByText('Confirmed totals entered at upload: Rebate $1,500.25'),
    ).toBeInTheDocument();
    const sent = form as FormData | null;
    expect(JSON.parse(sent?.get('manual_totals') as string)).toEqual({ Rebate: 1500.25 });
  });

  it('shows why processing failed', async () => {
    stubFetch({
      'GET /api/suppliers': () => json(suppliers),
      'GET /api/meta': () => json(meta),
      'GET /api/jobs': () => json([job({ status: 'failed' })]),
      'GET /api/jobs/42': () =>
        json(job({ status: 'failed', error_message: 'No column mapped to fee_amount' })),
    });
    await renderRoute('/upload?job=42');
    expect(await screen.findByText('Processing failed (job #42)')).toBeInTheDocument();
    expect(screen.getByText('No column mapped to fee_amount')).toBeInTheDocument();
  });

  it('shows the full error, technical details and log of a failed job', async () => {
    const user = userEvent.setup();
    const failed = job({
      status: 'failed',
      error_message: 'Unexpected error (KeyError): Fee',
      error_detail: 'Traceback (most recent call last):\n  File "processor.py"',
    });
    stubFetch({
      'GET /api/suppliers': () => json(suppliers),
      'GET /api/meta': () => json(meta),
      'GET /api/jobs': () => json([failed]),
      'GET /api/jobs/42': () => json(failed),
      'GET /api/jobs/42/files': () => json([]),
      'GET /api/jobs/42/exceptions': () =>
        json([
          {
            id: 1,
            exception_type: 'processing_error',
            message: 'Unexpected error (KeyError): Fee',
            severity: 'error',
            status: 'open',
            created_at: '2026-03-02T09:31:00',
          },
        ]),
    });
    await renderRoute('/upload');
    await user.click(await screen.findByRole('button', { name: 'Details of job 42' }));

    const dialog = await screen.findByRole('dialog', { name: 'Job #42' });
    expect(within(dialog).getByText('Why it failed')).toBeInTheDocument();
    expect(within(dialog).getByText(/Traceback \(most recent call last\)/)).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Copy error report' })).toBeInTheDocument();
    expect(await within(dialog).findByText('processing_error')).toBeInTheDocument();
  });

  it('deletes a job after confirmation and restores it from Deleted jobs', async () => {
    const user = userEvent.setup();
    const deleted = vi.fn();
    const restored = vi.fn();
    stubFetch({
      'GET /api/suppliers': () => json(suppliers),
      'GET /api/meta': () => json(meta),
      'GET /api/jobs': (request) =>
        new URL(request.url).searchParams.get('archived') === 'true'
          ? json([job({ id: 7, archived_at: '2026-03-03T10:00:00' })])
          : json([job()]),
      'DELETE /api/jobs/42': () => {
        deleted();
        return json(job({ archived_at: '2026-03-03T10:00:00' }));
      },
      'POST /api/jobs/7/restoration': () => {
        restored();
        return json(job({ id: 7 }));
      },
      'GET /api/dashboard': () => json({}),
    });
    await renderRoute('/upload');

    await user.click(await screen.findByRole('button', { name: 'Delete job 42' }));
    const dialog = await screen.findByRole('dialog', { name: 'Delete job #42?' });
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(deleted).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Delete job 42' }));
    await user.click(await screen.findByRole('button', { name: 'Delete job' }));
    await waitFor(() => {
      expect(deleted).toHaveBeenCalledTimes(1);
    });

    await user.click(screen.getByRole('radio', { name: 'Deleted' }));
    expect(await screen.findByRole('table', { name: 'Deleted jobs' })).toBeInTheDocument();
    await user.click(await screen.findByRole('button', { name: 'Restore job 7' }));
    await waitFor(() => {
      expect(restored).toHaveBeenCalledTimes(1);
    });
  });

  it('points to Admin when no suppliers exist', async () => {
    stubFetch({
      'GET /api/suppliers': () => json([]),
      'GET /api/meta': () => json(meta),
    });
    await renderRoute('/upload');
    expect(await screen.findByText('No supplier profiles configured')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Admin › Suppliers' })).toHaveAttribute(
      'href',
      '/admin/suppliers',
    );
  });
});
