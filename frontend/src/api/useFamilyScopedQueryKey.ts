import { scopeFamilyQueryKey } from './queryKeys';
import { useOptionalAuthFamilyId } from '../auth/AuthContext';

export { scopeFamilyQueryKey } from './queryKeys';

export function useFamilyIdScope(explicitFamilyId?: string | null): string | null {
  const authFamilyId = useOptionalAuthFamilyId();
  const candidate = explicitFamilyId ?? authFamilyId;
  const trimmed = candidate?.trim();
  return trimmed ? trimmed : null;
}

export function useFamilyScopedQueryKey<const T extends readonly unknown[]>(
  key: T,
  explicitFamilyId?: string | null,
) {
  const familyId = useFamilyIdScope(explicitFamilyId);
  return scopeFamilyQueryKey(familyId, key);
}
