import { isAiCacheScope } from './aiCacheScopes';
import type { AiOperationResultEntity, AiOperationResultProjection } from './types';

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === 'string';
}

function isOperationResultStatus(value: unknown): value is AiOperationResultProjection['result_status'] {
  return value === 'completed' || value === 'no_change' || value === 'failed' || value === 'reverted';
}

function isOperationExecutionMode(value: unknown): value is AiOperationResultProjection['execution_mode'] {
  return value === 'manual_approval' || value === 'policy_auto' || value === 'policy_no_change';
}

function isOperationStatus(value: unknown): value is NonNullable<AiOperationResultProjection['operation_status']> {
  return value === 'pending' || value === 'completed' || value === 'failed' || value === 'reverted';
}

function isRevertAvailability(value: unknown): value is AiOperationResultProjection['revert_availability'] {
  return value === 'available'
    || value === 'expired'
    || value === 'unsupported'
    || value === 'blocked'
    || value === 'reverted';
}

export function isAiOperationResultEntity(value: unknown): value is AiOperationResultEntity {
  if (!isRecord(value) || typeof value.id !== 'string' || typeof value.label !== 'string') return false;
  return (
    (value.entityType === undefined || isNullableString(value.entityType))
    && (value.operation === undefined || isNullableString(value.operation))
    && (value.operationLabel === undefined || isNullableString(value.operationLabel))
    && (value.updatedAt === undefined || isNullableString(value.updatedAt))
  );
}

export function isAiOperationResultProjection(value: unknown): value is AiOperationResultProjection {
  if (!isRecord(value)) return false;
  return (
    typeof value.draft_id === 'string'
    && isNullableString(value.operation_id)
    && isOperationResultStatus(value.result_status)
    && isOperationExecutionMode(value.execution_mode)
    && (value.operation_status === null || isOperationStatus(value.operation_status))
    && typeof value.execution_explanation === 'string'
    && isRevertAvailability(value.revert_availability)
    && isNullableString(value.revertible_until)
    && isNullableString(value.revert_blocked_code)
    && typeof value.server_now === 'string'
    && Array.isArray(value.entities)
    && value.entities.every(isAiOperationResultEntity)
    && Array.isArray(value.cache_scopes)
    && value.cache_scopes.every(isAiCacheScope)
  );
}
