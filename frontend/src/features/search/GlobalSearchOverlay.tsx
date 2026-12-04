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
import { buildGlobalSearchResultView, type GlobalSearchResultView } from './globalSearchModel';
import './search-route.css';

const GLOBAL_SEARCH_SCOPES: SearchEntityType[] = ['ingredient', 'food', 'recipe', 'meal_plan'];
const GLOBAL_SEARCH_LIMIT = 20;
const GLOBAL_SEARCH_GUIDE_ITEMS = [
  { key: 'ingredient', label: '食材库存', hint: '名称、分类、存放位置', icon: 'leaf' as const, tone: 'ingredient' },
  { key: 'food', label: '食物库', hint: '常吃、外卖、成品速食', icon: 'pot' as const, tone: 'food' },
  { key: 'recipe', label: '家常菜谱', hint: '菜名、主食材、做法', icon: 'list' as const, tone: 'recipe' },
  { key: 'meal_plan', label: '餐食计划', hint: '本周安排与餐次备注', icon: 'calendar' as const, tone: 'meal_plan' },
] as const;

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

function GlobalSearchResultRow(props: {
  id: string;
  result: GlobalSearchResultView;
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
          <strong>{props.result.title}</strong>
          <span className="global-search-result-meta">{props.result.meta}</span>
        </span>
        <span className="global-search-result-description">{props.result.description}</span>
        {props.result.matchReasons.length > 0 && (
          <span className="global-search-reason-row">
            {props.result.matchReasons.map((reason) => (
              <span key={reason}>{reason}</span>
            ))}
          </span>
        )}
      </span>
      <span className="global-search-type-pill">
        <DashboardIcon name={props.result.icon} />
        {props.result.typeLabel}
      </span>
    </button>
  );
}

function GlobalSearchDialog(props: {
  onClose: () => void;
  onSelect: (selection: GlobalSearchSelection) => void;
}) {
  const [query, setQuery] = useState('');
  const [activeIndex, setActiveIndex] = useState(-1);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const panelRef = useRef<HTMLElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const listboxId = useId();
  const searchComposition = useSearchCompositionState();
  const searchValue = useDebouncedSearchValue(query, { isComposing: searchComposition.isComposing });
  const trimmedQuery = query.trim();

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

  const familyScope = useFamilyIdScope();
  const searchQuery = useQuery({
    queryKey: scopeFamilyQueryKey(familyScope, queryKeys.search(searchValue, GLOBAL_SEARCH_SCOPES, GLOBAL_SEARCH_LIMIT, 0)),
    queryFn: () =>
      api.search({
        q: searchValue,
        scopes: GLOBAL_SEARCH_SCOPES,
        limit: GLOBAL_SEARCH_LIMIT,
        offset: 0,
      }),
    enabled: Boolean(searchValue),
  });

  const searchDataMatchesCurrentQuery = Boolean(searchValue) && searchQuery.data?.query === searchValue;
  const results = useMemo(
    () => (searchDataMatchesCurrentQuery ? searchQuery.data?.items ?? [] : []).map(buildGlobalSearchResultView),
    [searchDataMatchesCurrentQuery, searchQuery.data?.items]
  );
  const isWaitingForDebounce = Boolean(trimmedQuery) && !searchValue;
  const isLoading = isWaitingForDebounce || searchQuery.isFetching;
  const hasResolvedSearch = searchDataMatchesCurrentQuery && Boolean(searchValue);
  const hasSearchError = Boolean(searchValue) && searchQuery.isError && !searchQuery.isFetching;
  const visibleResults = hasSearchError ? [] : results;
  const showContent = hasResolvedSearch || hasSearchError;
  const degradedNotice = onsiteModelUsageOption(searchQuery.data?.degradation_code, 'rerank');

  useEffect(() => {
    setActiveIndex(-1);
  }, [searchValue, visibleResults.length, hasSearchError]);

  const activeResult = activeIndex >= 0 && activeIndex < visibleResults.length ? visibleResults[activeIndex] : null;
  const activeOptionId = activeResult ? `${listboxId}-option-${activeIndex}` : undefined;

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
      props.onSelect({
        entityType: activeResult.entityType,
        entityId: activeResult.entityId,
        item: activeResult.item,
      });
    }
  }

  return createPortal(
    <div ref={rootRef} className="global-search-root" role="dialog" aria-modal="true" aria-label="全局搜索">
      <button className="global-search-backdrop" type="button" tabIndex={-1} aria-hidden="true" onClick={props.onClose} />
      <section ref={panelRef} className={showContent ? 'global-search-panel has-content' : 'global-search-panel'} aria-label="全局搜索">
        <div className="global-search-input-row">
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
            placeholder="搜索食材、食物、菜谱、餐食计划"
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
              onClick={() => {
                setQuery('');
                setActiveIndex(-1);
                inputRef.current?.focus({ preventScroll: true });
              }}
            >
              清空
            </button>
          )}
          <button
            className="global-search-close"
            type="button"
            aria-label="关闭全局搜索"
            onClick={props.onClose}
          >
            <DashboardIcon name="x" />
          </button>
        </div>

        {!showContent && !isLoading && (
          <div className="global-search-guide" aria-label="可搜索范围">
            <p className="global-search-guide-title">支持跨厨房搜索以下内容</p>
            <div className="global-search-guide-grid">
              {GLOBAL_SEARCH_GUIDE_ITEMS.map((item) => (
                <div key={item.key} className={`global-search-guide-card global-search-result-${item.tone}`}>
                  <span className="global-search-guide-icon" aria-hidden="true">
                    <DashboardIcon name={item.icon} />
                  </span>
                  <div className="global-search-guide-copy">
                    <strong>{item.label}</strong>
                    <small>{item.hint}</small>
                  </div>
                </div>
              ))}
            </div>
            <p className="global-search-guide-shortcut">输入关键词即时检索 · Esc 关闭</p>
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
                    <p className="global-search-degraded">搜索结果可能不完整</p>
                  )
                )}
                {visibleResults.length > 0 && (
                  <div id={listboxId} className="global-search-result-list" role="listbox" aria-label="搜索结果">
                    {visibleResults.map((result, index) => (
                      <GlobalSearchResultRow
                        key={result.id}
                        id={`${listboxId}-option-${index}`}
                        result={result}
                        active={index === activeIndex}
                        onHighlight={() => setActiveIndex(index)}
                        onSelect={props.onSelect}
                      />
                    ))}
                  </div>
                )}
                {hasResolvedSearch && visibleResults.length === 0 && (
                  <p className="global-search-empty" role="status">
                    没找到匹配内容
                  </p>
                )}
              </>
            )}
          </div>
        )}
      </section>
    </div>,
    document.body
  );
}

export function GlobalSearchOverlay(props: GlobalSearchOverlayProps) {
  if (!props.open) return null;
  return <GlobalSearchDialog onClose={props.onClose} onSelect={props.onSelect} />;
}
