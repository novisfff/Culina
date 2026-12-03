export type FamilyMemoryScope = 'family' | 'member';

export type FamilyMemoryCategory =
  | 'preference'
  | 'appliance'
  | 'routine'
  | 'temporary_constraint'
  | 'recipe_note';

export type FamilyMemoryStatus = 'active' | 'superseded' | 'expired' | 'deleted';

export type FamilyMemorySourceType = 'explicit_user' | 'manual_ui' | 'reflection';

export interface FamilyMemory {
  id: string;
  family_id: string;
  scope: FamilyMemoryScope;
  subject_user_id: string | null;
  category: FamilyMemoryCategory;
  normalized_key: string;
  content: string;
  confidence: number;
  source_type: FamilyMemorySourceType;
  source_conversation_id: string | null;
  source_visibility: string | null;
  status: FamilyMemoryStatus;
  is_expired: boolean;
  expires_at: string | null;
  row_version: number;
  created_at: string;
  updated_at: string;
  created_by: string | null;
  updated_by: string | null;
  can_edit: boolean;
  can_delete: boolean;
  can_convert_to_member: boolean;
}

export interface FamilyMemoryListResponse {
  items: FamilyMemory[];
  total: number;
}

export interface CreateFamilyMemoryPayload {
  scope: FamilyMemoryScope;
  category: FamilyMemoryCategory;
  content: string;
  normalized_key?: string | null;
  expires_at?: string | null;
}

export interface UpdateFamilyMemoryPayload {
  scope?: FamilyMemoryScope;
  category?: FamilyMemoryCategory;
  content?: string;
  normalized_key?: string | null;
  expires_at?: string | null;
  clear_expires_at?: boolean;
  expected_row_version?: number;
}

export interface DeleteFamilyMemoryResponse {
  deleted: boolean;
  id: string;
}
