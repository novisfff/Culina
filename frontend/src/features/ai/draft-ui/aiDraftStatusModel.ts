import type { AiDraftResolvedStatus } from './types';

export type ResolvedDraftStatusCopy = {
  approved: string;
  rejected: string;
  expired: string;
  cancelled: string;
};

export function normalizeDraftResolvedStatus(status: string | null | undefined): AiDraftResolvedStatus {
  if (
    status === 'approved'
    || status === 'rejected'
    || status === 'expired'
    || status === 'cancelled'
    || status === 'canceled'
  ) {
    return status;
  }
  return 'expired';
}

export function isDraftCancelledStatus(status: string | null | undefined) {
  return status === 'cancelled' || status === 'canceled';
}

export function resolveDraftStatusCopy(
  status: string | null | undefined,
  copy: ResolvedDraftStatusCopy,
): string {
  const normalized = normalizeDraftResolvedStatus(status);
  if (normalized === 'approved') return copy.approved;
  if (normalized === 'rejected') return copy.rejected;
  if (normalized === 'cancelled' || normalized === 'canceled') return copy.cancelled;
  return copy.expired;
}
