import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../api/client';
import { queryKeys, scopeFamilyQueryKey } from '../../api/queryKeys';
import { useFamilyIdScope } from '../../auth/AuthContext';
import type { SearchEntityType, SearchResultItem } from '../../api/types/search';
import { messageFromApiError } from '../../app/appErrorModel';
import { DashboardIcon } from '../../app/shellIcons';
import { MediaWithPlaceholder } from '../../components/MediaPlaceholder';
import { StateBlock } from '../../components/ui-kit';
import { useOverlayFocusLifecycle } from '../../components/ui-kit/useOverlayFocusLifecycle';
import { useDebouncedSearchValue, useSearchCompositionState } from '../../hooks/useDebouncedValue';
import { resolveAssetUrl } from '../../lib/assets';
import { useOverlayBackStack } from '../../lib/historyBackStack';
import { ModelUsageDegradationNotice, onsiteModelUsageOption } from '../model-usage/ModelUsageDegradationNotice';
import {
  buildGlobalSearchResultView,
  clearRecentGlobalSearches,
  getGlobalSearchScopeOption,
  GLOBAL_SEARCH_SCOPE_OPTIONS,
  pushRecentGlobalSearch,
  readRecentGlobalSearches,
  splitHighlightedText,
  type GlobalSearchResultView,
  type GlobalSearchScopeKey,
} from './globalSearchModel';
import './search-route.css';

const GLOBAL_SEARCH_LIMIT = 20;

export type GlobalSearchSelection = {
  entityType: SearchEntityType;
  entityId: string;
  item: SearchResultItem;
};

export type GlobalSearchOverlayProps = {
  open: boolean;
  onClose: () => void;
  onSelect: (selection: GlobalSearchSelection) => void;
};

function RecentClockIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.9"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 7.5V12l3 1.8" />
    </svg>
  );
}

function HighlightedText(props: { text: string; query: string }) {
  const segments = useMemo(() => splitHighlightedText(props.text, props.query), [props.text, props.query]);
  return (
    <>
      {segments.map((segment, index) =>
        segment.highlighted ? (
          <mark key={`${index}-${segment.text}`} className="global-search-highlight">
            {segment.text}
          </mark>
        ) : (
          <span key={`${index}-${segment.text}`}>{segment.text}</span>
        ),
      )}
    </>
  );
}

function GlobalSearchResultRow(props: {
  id: string;
  result: GlobalSearchResultView;
  query: string;
  active: boolean;
  onHighlight: () => void;
  onSelect: (selection: GlobalSearchSelection) => void;
}) {
  const imageUrl = props.result.imageUrl ? resolveAssetUrl(props.result.imageUrl) ?? props.result.imageUrl : undefined;
  const rowRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (props.active) {
      rowRef.current?.scrollIntoView?.({ block: 'nearest' });
    }
  }, [props.active]);

  const primaryReason = props.result.matchReasons[0];
  const mobileSecondaryLine = props.result.meta
    ? `${props.result.description} · ${props.result.meta}`
    : props.result.description;

  return (
    <button
      ref={rowRef}
      id={props.id}
      type="button"
      role="option"
      aria-selected={props.active}
      className={`global-search-result global-search-result-${props.result.tone}${props.active ? ' is-active' : ''}`}
      onMouseEnter={props.onHighlight}
      onFocus={props.onHighlight}
      onClick={() =>
        props.onSelect({
          entityType: props.result.entityType,
          entityId: props.result.entityId,
          item: props.result.item,
        })
      }
    >
      <span className="global-search-result-media">
        {imageUrl ? (
          <MediaWithPlaceholder src={imageUrl} alt="" showLabel={false} />
        ) : (
          <span className="global-search-result-icon" aria-hidden="true">
            <DashboardIcon name={props.result.icon} />
          </span>
        )}
      </span>
      <span className="global-search-result-main">
        <span className="global-search-result-head">
          <span className="global-search-result-title-group">
            <strong>
              <HighlightedText text={props.result.title} query={props.query} />
            </strong>
            {props.result.meta && <span className="global-search-result-meta">{props.result.meta}</span>}
          </span>
          <span className="global-search-type-pill global-search-type-pill-inline" aria-hidden="true">
            {props.result.typeLabel}
          </span>
        </span>
        <span className="global-search-result-description">
          <span className="global-search-result-description-desktop">
            <HighlightedText text={props.result.description} query={props.query} />
          </span>
          <span className="global-search-result-description-mobile">
            <HighlightedText text={mobileSecondaryLine} query={props.query} />
          </span>
        </span>
      </span>
      <span className="global-search-result-trailing">
        {primaryReason && <span className="global-search-reason-pill">{primaryReason}</span>}
        <span className="global-search-type-pill global-search-type-pill-desktop">
          <DashboardIcon name={props.result.icon} />
          {props.result.typeLabel}
        </span>
        <span className="global-search-result-chevron" aria-hidden="true">
          <DashboardIcon name="chevron" />
        </span>
      </span>
    </button>
  );
}

function GlobalSearchDialog(props: {
  onClose: () => void;
  onSelect: (selection: GlobalSearchSelection) => void;
}) {
  const familyScope = useFamilyIdScope();
  const [query, setQuery] = useState('');
  const [scope, setScope] = useState<GlobalSearchScopeKey>('all');
  const [activeIndex, setActiveIndex] = useState(-1);
  const [recentSearches, setRecentSearches] = useState<string[]>(() => readRecentGlobalSearches(familyScope));
  const rootRef = useRef<HTMLDivElement | null>(null);
  const panelRef = useRef<HTMLElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const listboxId = useId();
  const searchComposition = useSearchCompositionState();
  const searchValue = useDebouncedSearchValue(query, { isComposing: searchComposition.isComposing });
  const trimmedQuery = query.trim();
  const activeScopeOption = getGlobalSearchScopeOption(scope);

  useEffect(() => {
    setRecentSearches(readRecentGlobalSearches(familyScope));
  }, [familyScope]);

  useOverlayFocusLifecycle({
    rootRef,
    focusScopeRef: panelRef,
    initialFocusRef: inputRef,
    onClose: props.onClose,
  });

  useOverlayBackStack({
    busy: false,
    onClose: props.onClose,
  });

  const searchQuery = useQuery({
    queryKey: scopeFamilyQueryKey(
      familyScope,
      queryKeys.search(searchValue, activeScopeOption.scopes, GLOBAL_SEARCH_LIMIT, 0),
    ),
    queryFn: () =>
      api.search({
        q: searchValue,
        scopes: activeScopeOption.scopes,
        limit: GLOBAL_SEARCH_LIMIT,
        offset: 0,
      }),
    enabled: Boolean(searchValue),
  });

  const searchDataMatchesCurrentQuery = Boolean(searchValue) && searchQuery.data?.query === searchValue;
  const results = useMemo(
    () => (searchDataMatchesCurrentQuery ? searchQuery.data?.items ?? [] : []).map(buildGlobalSearchResultView),
    [searchDataMatchesCurrentQuery, searchQuery.data?.items],
  );
  const isWaitingForDebounce = Boolean(trimmedQuery) && !searchValue;
  const isLoading = isWaitingForDebounce || searchQuery.isFetching;
  const hasResolvedSearch = searchDataMatchesCurrentQuery && Boolean(searchValue);
  const hasSearchError = Boolean(searchValue) && searchQuery.isError && !searchQuery.isFetching;
  const visibleResults = hasSearchError ? [] : results;
  const showContent = hasResolvedSearch || hasSearchError;
  const showSkeleton = Boolean(trimmedQuery) && isLoading && !showContent;
  const showIdle = !trimmedQuery;
  const totalCount = Math.max(visibleResults.length, searchQuery.data?.total ?? 0);
  const degradedNotice = onsiteModelUsageOption(searchQuery.data?.degradation_code, 'rerank');

  useEffect(() => {
    setActiveIndex(-1);
  }, [searchValue, scope, visibleResults.length, hasSearchError]);

  const activeResult = activeIndex >= 0 && activeIndex < visibleResults.length ? visibleResults[activeIndex] : null;
  const activeOptionId = activeResult ? `${listboxId}-option-${activeIndex}` : undefined;

  function handleSelectResult(selection: GlobalSearchSelection) {
    if (trimmedQuery) {
      setRecentSearches(pushRecentGlobalSearch(familyScope, trimmedQuery));
    }
    props.onSelect(selection);
  }

  function handleScopeChange(nextScope: GlobalSearchScopeKey) {
    setScope(nextScope);
    setActiveIndex(-1);
    inputRef.current?.focus({ preventScroll: true });
  }

  function handleClearQuery() {
    setQuery('');
    setActiveIndex(-1);
    inputRef.current?.focus({ preventScroll: true });
  }

  function handlePickRecent(term: string) {
    setQuery(term);
    setActiveIndex(-1);
    inputRef.current?.focus({ preventScroll: true });
  }

  function handleClearRecent() {
    setRecentSearches(clearRecentGlobalSearches(familyScope));
    inputRef.current?.focus({ preventScroll: true });
  }

  function handleInputKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (searchComposition.isComposing) return;
    if (visibleResults.length === 0) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setActiveIndex((current) => (current + 1) % visibleResults.length);
      return;
    }
    if (event.key === 'ArrowUp') {
      event.preventDefault();
      setActiveIndex((current) => (current <= 0 ? visibleResults.length - 1 : current - 1));
      return;
    }
    if (event.key === 'Home') {
      event.preventDefault();
      setActiveIndex(0);
      return;
    }
    if (event.key === 'End') {
      event.preventDefault();
      setActiveIndex(visibleResults.length - 1);
      return;
    }
    if (event.key === 'Enter' && activeResult) {
      event.preventDefault();
      handleSelectResult({
        entityType: activeResult.entityType,
        entityId: activeResult.entityId,
        item: activeResult.item,
      });
    }
  }

  return createPortal(
    <div ref={rootRef} className="global-search-root" role="dialog" aria-modal="true" aria-label="全局搜索">
      <button className="global-search-backdrop" type="button" tabIndex={-1} aria-hidden="true" onClick={props.onClose} />
      <section
        ref={panelRef}
        className={showContent || showSkeleton ? 'global-search-panel has-content' : 'global-search-panel'}
        aria-label="全局搜索"
      >
        <div className="global-search-header">
          <div className="global-search-input-row">
            <div className="global-search-input-box">
              <span className="global-search-input-icon" aria-hidden="true">
                <DashboardIcon name="search" />
              </span>
              <input
                ref={inputRef}
                role="combobox"
                aria-autocomplete="list"
                aria-expanded={showContent && visibleResults.length > 0}
                aria-controls={visibleResults.length > 0 ? listboxId : undefined}
                aria-activedescendant={activeOptionId}
                value={query}
                placeholder={activeScopeOption.placeholder}
                aria-label="搜索食材、食物、菜谱、餐食计划"
                onChange={(event) => setQuery(event.target.value)}
                onKeyDown={handleInputKeyDown}
                onCompositionStart={searchComposition.onCompositionStart}
                onCompositionEnd={searchComposition.onCompositionEnd}
              />
              {isLoading && (
                <span className="search-loading-indicator global-search-loading" aria-label="正在搜索" role="status" />
              )}
              {trimmedQuery && (
                <button
                  className="global-search-clear"
                  type="button"
                  aria-label="清空搜索"
                  onClick={handleClearQuery}
                >
                  <span className="global-search-clear-circle" aria-hidden="true">
                    <DashboardIcon name="x" />
                  </span>
                </button>
              )}
            </div>
            <button
              className="global-search-close"
              type="button"
              aria-label="关闭全局搜索"
              onClick={props.onClose}
            >
              <span className="global-search-close-icon" aria-hidden="true">
                <DashboardIcon name="x" />
              </span>
              <span className="global-search-close-label" aria-hidden="true">
                取消
              </span>
            </button>
          </div>

          <div className="global-search-scope-bar" role="tablist" aria-label="搜索范围">
            {GLOBAL_SEARCH_SCOPE_OPTIONS.map((option) => {
              const selected = option.key === scope;
              return (
                <button
                  key={option.key}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  className={`global-search-scope-tab${option.tone ? ` global-search-result-${option.tone}` : ''}${selected ? ' is-active' : ''}`}
                  onClick={() => handleScopeChange(option.key)}
                >
                  <span className="global-search-scope-pill">
                    {option.icon && (
                      <span className="global-search-scope-icon" aria-hidden="true">
                        <DashboardIcon name={option.icon} />
                      </span>
                    )}
                    <span>{option.label}</span>
                  </span>
                </button>
              );
            })}
          </div>
        </div>

        {showIdle && (
          <div className="global-search-idle">
            {recentSearches.length > 0 ? (
              <div className="global-search-recent" aria-label="最近搜索">
                <div className="global-search-recent-head">
                  <span className="global-search-recent-title">
                    <RecentClockIcon />
                    最近搜索
                  </span>
                  <button
                    type="button"
                    className="global-search-recent-clear"
                    onClick={handleClearRecent}
                  >
                    清空
                  </button>
                </div>
                <div className="global-search-recent-list">
                  {recentSearches.map((term) => (
                    <button
                      key={term}
                      type="button"
                      className="global-search-recent-chip"
                      onClick={() => handlePickRecent(term)}
                    >
                      {term}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              <div className="global-search-idle-hint">
                <span>{activeScopeOption.emptyHint}</span>
                <span className="global-search-idle-shortcut">Esc 关闭</span>
              </div>
            )}
          </div>
        )}

        {showSkeleton && (
          <div className="global-search-content global-search-skeleton" aria-busy="true" aria-label="正在搜索">
            <p className="global-search-summary-text">正在检索“{trimmedQuery}”…</p>
            <div className="global-search-skeleton-list" aria-hidden="true">
              {[0, 1, 2].map((index) => (
                <div key={index} className="global-search-skeleton-row">
                  <span className="global-search-skeleton-thumb" />
                  <span className="global-search-skeleton-lines">
                    <span className="global-search-skeleton-line is-title" />
                    <span className="global-search-skeleton-line is-desc" />
                  </span>
                </div>
              ))}
            </div>
          </div>
        )}

        {showContent && (
          <div className="global-search-content">
            {hasSearchError ? (
              <StateBlock
                status="error"
                className="global-search-error"
                title="搜索暂时不可用"
                description={messageFromApiError(searchQuery.error, '请检查网络连接后重试。')}
                actionLabel="重试搜索"
                onAction={() => void searchQuery.refetch()}
              />
            ) : (
              <>
                {searchDataMatchesCurrentQuery && searchQuery.data?.degraded && (
                  degradedNotice ? (
                    <ModelUsageDegradationNotice
                      capability="rerank"
                      code={searchQuery.data?.degradation_code}
                    />
                  ) : (
                    <p className="global-search-degraded">
                      {searchDegradationFallbackMessage(searchQuery.data?.degradation_code)}
                    </p>
                  )
                )}
                {visibleResults.length > 0 && (
                  <>
                    <div className="global-search-summary">
                      <span className="global-search-summary-text">
                        {scope === 'all'
                          ? `找到 ${totalCount} 条结果`
                          : `${activeScopeOption.fullLabel} · ${totalCount} 条`}
                      </span>
                      {scope !== 'all' && (
                        <button
                          type="button"
                          className="global-search-summary-action"
                          onClick={() => handleScopeChange('all')}
                        >
                          查看全部
                        </button>
                      )}
                    </div>
                    <div id={listboxId} className="global-search-result-list" role="listbox" aria-label="搜索结果">
                      {visibleResults.map((result, index) => (
                        <GlobalSearchResultRow
                          key={result.id}
                          id={`${listboxId}-option-${index}`}
                          result={result}
                          query={searchValue}
                          active={index === activeIndex}
                          onHighlight={() => setActiveIndex(index)}
                          onSelect={handleSelectResult}
                        />
                      ))}
                    </div>
                  </>
                )}
                {hasResolvedSearch && visibleResults.length === 0 && (
                  <div className="global-search-empty" role="status">
                    <p className="global-search-empty-title">
                      {scope === 'all'
                        ? '没找到匹配内容'
                        : `「${activeScopeOption.fullLabel}」中没找到匹配内容`}
                    </p>
                    <p className="global-search-empty-hint">
                      {scope !== 'all'
                        ? '可以切回全部范围检索，或换个更简短的关键词试试。'
                        : '试试更简短的关键词，如食材名、菜名或存放位置。'}
                    </p>
                    <div className="global-search-empty-actions">
                      {scope !== 'all' && (
                        <button
                          type="button"
                          className="global-search-empty-primary"
                          onClick={() => handleScopeChange('all')}
                        >
                          在全部范围中搜索
                        </button>
                      )}
                      <button
                        type="button"
                        className="global-search-empty-secondary"
                        onClick={handleClearQuery}
                      >
                        清空搜索
                      </button>
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        )}

        {showContent && !hasSearchError && visibleResults.length > 0 && (
          <div className="global-search-footer" aria-hidden="true">
            <div className="global-search-footer-keys">
              <span>
                <kbd>↑↓</kbd> 选择
              </span>
              <span>
                <kbd>Enter</kbd> 打开
              </span>
              <span>
                <kbd>Esc</kbd> 关闭
              </span>
            </div>
            <span>跨厨房混合检索</span>
          </div>
        )}
      </section>
    </div>,
    document.body,
  );
}

function searchDegradationFallbackMessage(code: string | null | undefined): string {
  if (code === 'search_vector_unavailable') {
    return '向量检索服务暂时不可用，当前仅展示关键词匹配结果。';
  }
  if (code === 'search_embedding_unavailable') {
    return '语义向量服务暂时不可用，当前仅展示关键词匹配结果。';
  }
  if (code === 'search_embedding_provisioning') {
    return '语义索引正在建立中，当前暂用关键词匹配结果。';
  }
  return '搜索结果可能不完整';
}

export function GlobalSearchOverlay(props: GlobalSearchOverlayProps) {
  if (!props.open) return null;
  return <GlobalSearchDialog onClose={props.onClose} onSelect={props.onSelect} />;
}
