import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type { AiApprovalRequest, FamilyMemory } from '../../api/types';
import { AiFamilyMemoryDraftView, validateFamilyMemoryDraftForSubmit } from '../../components/ai/draft-ui/views/AiFamilyMemoryDraftView';
import { FamilyMemoriesModal } from './FamilyMemoriesModal';

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      getFamilyMemories: vi.fn(),
      createFamilyMemory: vi.fn(),
      updateFamilyMemory: vi.fn(),
      deleteFamilyMemory: vi.fn(),
    },
  };
});

const SHARED_MEMORY: FamilyMemory = {
  id: 'family_memory-shared',
  family_id: 'family-1',
  scope: 'family',
  subject_user_id: null,
  category: 'appliance',
  normalized_key: 'appliance:air_fryer',
  content: '家里没有烤箱，只有空气炸锅',
  confidence: 1,
  source_type: 'explicit_user',
  source_conversation_id: 'conv-1',
  source_visibility: 'family',
  status: 'active',
  is_expired: false,
  expires_at: null,
  row_version: 1,
  created_at: '2026-12-03T10:00:00+00:00',
  updated_at: '2026-12-03T10:00:00+00:00',
  created_by: 'user-1',
  updated_by: 'user-1',
  can_edit: true,
  can_delete: true,
  can_convert_to_member: true,
};

const PRIVATE_MEMORY: FamilyMemory = {
  ...SHARED_MEMORY,
  id: 'family_memory-private',
  scope: 'member',
  subject_user_id: 'user-1',
  category: 'temporary_constraint',
  normalized_key: 'temporary_constraint:cut',
  content: '我这周减脂，晚餐少油',
  source_type: 'manual_ui',
};

function renderWithQueryClient(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe('FamilyMemoriesModal', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(api.getFamilyMemories).mockResolvedValue({
      items: [SHARED_MEMORY, PRIVATE_MEMORY],
      total: 2,
    });
    vi.mocked(api.createFamilyMemory).mockResolvedValue(SHARED_MEMORY);
    vi.mocked(api.deleteFamilyMemory).mockResolvedValue({ deleted: true, id: PRIVATE_MEMORY.id });
  });

  it('lists family and private memories, filters by scope, and creates a new memory explicitly', async () => {
    renderWithQueryClient(<FamilyMemoriesModal open familyId="family-1" onClose={() => undefined} />);

    expect(await screen.findByText('家里没有烤箱，只有空气炸锅')).toBeInTheDocument();
    expect(screen.getByText('我这周减脂，晚餐少油')).toBeInTheDocument();
    expect(screen.getByText(/过敏、蚕豆病等长期忌口/)).toBeInTheDocument();

    // Filter to family-only
    const filterGroup = screen.getByRole('radiogroup', { name: '按可见范围筛选记忆' });
    fireEvent.click(filterGroup.querySelectorAll('button')[1]);
    expect(screen.getByText('家里没有烤箱，只有空气炸锅')).toBeInTheDocument();
    expect(screen.queryByText('我这周减脂，晚餐少油')).not.toBeInTheDocument();

    // Open create form and submit
    fireEvent.click(screen.getByRole('button', { name: '新增一条记忆' }));
    const textarea = screen.getByPlaceholderText(/家里没有烤箱只有空气炸锅/);
    fireEvent.change(textarea, { target: { value: '工作日晚上 30 分钟内开饭' } });
    fireEvent.click(screen.getByRole('button', { name: '保存记忆' }));

    await waitFor(() => {
      expect(api.createFamilyMemory).toHaveBeenCalledWith({
        scope: 'family',
        category: 'appliance',
        content: '工作日晚上 30 分钟内开饭',
      });
    });
  });

  it('asks for explicit confirmation before deleting a memory', async () => {
    renderWithQueryClient(<FamilyMemoriesModal open familyId="family-1" onClose={() => undefined} />);
    expect(await screen.findByText('我这周减脂，晚餐少油')).toBeInTheDocument();

    const deleteButtons = screen.getAllByRole('button', { name: '删除' });
    fireEvent.click(deleteButtons[1]);
    expect(await screen.findByText('确认删除这条记忆？')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: '确认删除' }));
    await waitFor(() => {
      expect(api.deleteFamilyMemory).toHaveBeenCalledWith('family_memory-private', 1);
    });
  });
});

describe('AiFamilyMemoryDraftView', () => {
  it('lets the user switch between private and family scope and validates content', () => {
    const onDraftChange = vi.fn();
    render(
      <AiFamilyMemoryDraftView
        draft={{
          draftType: 'family_memory',
          schemaVersion: 'family_memory.v1',
          action: 'create',
          scope: 'member',
          category: 'appliance',
          content: '家里只有空气炸锅',
        }}
        readonly={false}
        status={'pending' as AiApprovalRequest['status']}
        onDraftChange={onDraftChange}
      />,
    );

    expect(screen.getByText(/仅我可见：只在你自己的私密会话中生效/)).toBeInTheDocument();
    const scopeGroup = screen.getByRole('radiogroup', { name: '选择记忆可见范围' });
    fireEvent.click(scopeGroup.querySelectorAll('button')[1]);
    expect(onDraftChange).toHaveBeenCalledWith(
      expect.objectContaining({ scope: 'family' }),
    );
    expect(validateFamilyMemoryDraftForSubmit({ action: 'create', content: '   ' })).toContain('填写');
    expect(validateFamilyMemoryDraftForSubmit({ action: 'create', content: '家里只有空气炸锅' })).toBe('');
  });
});
