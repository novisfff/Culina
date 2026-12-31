import { useEffect, useState, type Dispatch, type FormEvent, type ReactNode, type SetStateAction } from 'react';
import { resolveAssetUrl } from '../../lib/assets';
import { normalizeIngredientUnit } from '../../lib/ingredientUnits';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import {
  ActionButton,
  Badge,
  ComboboxField,
  DatePickerField,
  DropdownSelect,
  FormActions,
  ImageComposer,
  OptionChipGroup,
  ScrollFadeStrip,
  WorkspaceModal,
  WorkspaceOverlayFrame,
  WorkspaceSubpageShell,
} from '../ui-kit';
import type {
  ExactTransitionResolution,
  InventoryAvailabilityLevel,
  InventoryStatus,
  PresenceTransitionResolution,
} from '../../api/types';
import {
  createIngredientUnitConversionDraft,
  formatNumericString,
  INVENTORY_STORAGE_PRESETS,
  type IngredientCreateFormState,
} from './ingredientWorkspaceForms';
import { EntityDeletionDangerZone } from '../../features/deletion/EntityDeletionDangerZone';

const EXPIRY_DAY_QUICK_PRESETS = [3, 7, 14, 30] as const;
const QUICK_UNIT_PRIORITY = ['个', 'g', '盒', '袋', '瓶', '根', '份'] as const;
const INVENTORY_STATUS_OPTIONS: Array<{ value: InventoryStatus; label: string }> = [
  { value: 'fresh', label: '新鲜' },
  { value: 'opened', label: '已开封' },
  { value: 'frozen', label: '冷冻' },
  { value: 'expiring', label: '临期' },
];

export function IngredientCategoryIcon(props: { name: string }) {
  switch (props.name) {
    case 'vegetable':
      return (
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M7 17c6.2-.4 9.6-3.6 10.5-10.3C10.8 7.4 7.4 10.7 7 17Z" />
          <path d="M7 17c2.8-3.4 5.4-5.4 9-7" />
        </svg>
      );
    case 'fruit':
      return (
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M12 8.2c4.1-2.5 7.1.1 7.1 4.4 0 4.8-3.2 7.2-7.1 7.2s-7.1-2.4-7.1-7.2c0-4.3 3-6.9 7.1-4.4Z" />
          <path d="M12 8.2c-.2-1.7.3-3 1.8-4" />
          <path d="M13.8 5.4c1.3-.6 2.6-.4 3.7.6-1.3.8-2.5.9-3.7-.6Z" />
        </svg>
      );
    case 'meat':
      return (
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M7.2 15.8c-2-2.8-.8-7.5 3.1-9.4 4.1-2 8.5-.5 9.1 3 .6 3.2-1.7 7.1-5.5 8.6-2.8 1.1-5.1.2-6.7-2.2Z" />
          <path d="M10.2 13.7c-1-1.4-.4-3.7 1.6-4.6 2-.9 4.1-.2 4.4 1.4.3 1.6-.8 3.5-2.7 4.2-1.4.5-2.5.1-3.3-1Z" />
        </svg>
      );
    case 'fish':
      return (
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M4.5 12c2.3-3.2 5.1-4.8 8.4-4.8 2.6 0 4.9 1.2 6.6 3.4" />
          <path d="M4.5 12c2.3 3.2 5.1 4.8 8.4 4.8 2.6 0 4.9-1.2 6.6-3.4" />
          <path d="M19.5 10.6 22 8.8v6.4l-2.5-1.8" />
          <path d="M9.5 8.2c.9 1.2.9 6.4 0 7.6" />
          <path d="M16.2 11.2h.01" />
        </svg>
      );
    case 'egg':
      return (
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M12 4.5c3.6 0 6.2 4.2 6.2 8.7 0 4-2.4 6.3-6.2 6.3s-6.2-2.3-6.2-6.3c0-4.5 2.6-8.7 6.2-8.7Z" />
          <path d="M9.4 14.4c1.3 1.1 3.9 1.1 5.2 0" />
        </svg>
      );
    case 'tofu':
      return (
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M6 8.5 12 5l6 3.5v7L12 19l-6-3.5Z" />
          <path d="M6 8.5 12 12l6-3.5" />
          <path d="M12 12v7" />
        </svg>
      );
    case 'staple':
      return (
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M5 12.2h14c-.4 4.2-2.9 6.3-7 6.3s-6.6-2.1-7-6.3Z" />
          <path d="M7.8 9.4c1.2-1.5 2.6-2.2 4.2-2.2s3 .7 4.2 2.2" />
          <path d="M8.5 15.2h7" />
        </svg>
      );
    case 'dryGoods':
      return (
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M8 5.5h8l1.4 4v9H6.6v-9Z" />
          <path d="M8 5.5c1.4 1.3 6.6 1.3 8 0" />
          <path d="M9 12h6" />
          <path d="M9 15h4" />
        </svg>
      );
    case 'seasoning':
      return (
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M9.2 7.5h5.6" />
          <path d="M10 7.5V5h4v2.5" />
          <path d="M8.4 10.5h7.2l.8 8.5H7.6Z" />
          <path d="M10.2 13.8h3.6" />
          <path d="M10.6 16.2h2.8" />
        </svg>
      );
    default:
      return (
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M7.5 12h.01" />
          <path d="M12 12h.01" />
          <path d="M16.5 12h.01" />
          <circle cx="12" cy="12" r="7" />
        </svg>
      );
  }
}

type TrackingTransitionDraftView = {
  targetMode: IngredientCreateFormState['quantityTrackingMode'];
  presenceResolution: PresenceTransitionResolution;
  exactResolution: ExactTransitionResolution;
};

type IngredientEditorViewProps = {
  activePanelBackLabel: string;
  isEditingIngredient: boolean;
  ingredientForm: IngredientCreateFormState;
  setIngredientForm: Dispatch<SetStateAction<IngredientCreateFormState>>;
  ingredientVisibleCategoryPresets: Array<{ label: string; icon: string }>;
  ingredientCategoryIsVisiblePreset: boolean;
  showIngredientCategoryCustomInput: boolean;
  setIngredientCustomCategoryOpen: (next: boolean) => void;
  applyIngredientCategoryPreset: (category: string) => void;
  ingredientUnitAdvancedOpen: boolean;
  setIngredientUnitAdvancedOpen: (next: boolean) => void;
  ingredientUnitOptions: string[];
  ingredientUsesCustomUnit: boolean;
  ingredientUsesCustomStorage: boolean;
  trimmedIngredientUnit: string;
  ingredientDefaultExpiryRangeValue: number;
  ingredientLowStockEnabled: boolean;
  ingredientLowStockValue: number;
  ingredientLowStockStep: number;
  ingredientLowStockQuickValues: number[];
  ingredientPreviewImage: { url: string; alt?: string } | null | undefined;
  createSummaryItems: Array<{ label: string; value: string }>;
  createChecklistItems: Array<{ label: string; done: boolean; optional?: boolean }>;
  createCanSubmit: boolean;
  ingredientImageState: {
    isGenerating: boolean;
    errorMessage: string | null;
  };
  trackingTransitionDraft?: TrackingTransitionDraftView | null;
  trackingTransitionBusy?: boolean;
  trackingTransitionError?: string | null;
  onCancelTrackingTransition?: () => void;
  onUpdatePresenceResolution?: (patch: Partial<PresenceTransitionResolution>) => void;
  onUpdateExactResolution?: (patch: Partial<ExactTransitionResolution>) => void;
  onConfirmTrackingTransition?: () => void;
  onUploadImage: (files: FileList | null) => void;
  onGenerateImage: (mode: 'reference' | 'text') => void;
  onResetImage: () => void;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  onSaveWithoutRestock: () => void;
  onBack: () => void;
  onTriggerDelete?: () => void;
  isCreatingIngredient?: boolean;
  isUpdatingIngredient?: boolean;
  isDeletingIngredient?: boolean;
  embedded?: boolean;
  formId?: string;
  hideInlineFooter?: boolean;
  renderIcon: (name: string) => ReactNode;
  renderStorageIcon: (storage: string) => ReactNode;
};

export function IngredientEditorView(props: IngredientEditorViewProps) {
  const showSideRail = !props.embedded && !props.hideInlineFooter;
  const hasCustomRestockRules =
    props.ingredientForm.defaultExpiryMode !== 'none' || props.ingredientLowStockEnabled;
  const [restockRulesOpen, setRestockRulesOpen] = useState(hasCustomRestockRules);
  const [unitsExpanded, setUnitsExpanded] = useState(false);
  const [mobileCategoryExpanded, setMobileCategoryExpanded] = useState(false);

  useEffect(() => {
    if (hasCustomRestockRules) {
      setRestockRulesOpen(true);
    }
  }, [hasCustomRestockRules]);

  const restockRuleSummary = [
    props.ingredientForm.defaultExpiryMode === 'days'
      ? `买后 ${props.ingredientDefaultExpiryRangeValue || 3} 天到期`
      : props.ingredientForm.defaultExpiryMode === 'manual_date'
        ? '填写包装到期日'
        : '不设到期',
    props.ingredientForm.quantityTrackingMode === 'not_track_quantity'
      ? '仅记有无'
      : props.ingredientLowStockEnabled
        ? `低于 ${formatNumericString(props.ingredientLowStockValue)} ${props.ingredientForm.defaultUnit || '个'} 提醒`
        : '不设低库存提醒',
  ].join(' · ');

  const quickUnits = (() => {
    const preferred = QUICK_UNIT_PRIORITY.filter((unit) => props.ingredientUnitOptions.includes(unit));
    const base = preferred.length > 0 ? [...preferred] : props.ingredientUnitOptions.slice(0, 7);
    const current = props.ingredientForm.defaultUnit;
    if (current && !props.ingredientUsesCustomUnit && props.ingredientUnitOptions.includes(current) && !base.includes(current)) {
      return [current, ...base.slice(0, Math.max(0, base.length - 1))];
    }
    return base;
  })();
  const visibleUnits = unitsExpanded ? props.ingredientUnitOptions : quickUnits;
  const hiddenUnitCount = Math.max(0, props.ingredientUnitOptions.length - quickUnits.length);
  const totalCategoryCount = props.ingredientVisibleCategoryPresets.length + 1;
  const unitDisplay = props.ingredientForm.defaultUnit || '个';
  const lowStockQuickValues = props.ingredientLowStockQuickValues.slice(0, 4);

  const adjustExpiryDays = (delta: number) => {
    const current = props.ingredientDefaultExpiryRangeValue || 3;
    const next = Math.max(1, Math.min(365, current + delta));
    props.setIngredientForm({ ...props.ingredientForm, defaultExpiryDays: String(next) });
  };

  const adjustLowStockValue = (delta: number) => {
    const step = props.ingredientLowStockStep || 1;
    const next = Math.max(step, Number((props.ingredientLowStockValue + delta * step).toFixed(2)));
    props.setIngredientForm({ ...props.ingredientForm, defaultLowStockThreshold: formatNumericString(next) });
  };

  const editorContent = (
    <WorkspaceSubpageShell className="ingredients-workspace-subpage ingredients-create-workspace">
      {!props.embedded && (
        <header className="ingredients-create-header">
          <div className="ingredients-create-titleblock">
            <button className="workspace-back-link ingredient-detail-back" type="button" onClick={props.onBack}>
              ← {props.isEditingIngredient ? '返回食材详情' : props.activePanelBackLabel}
            </button>
            <p className="eyebrow">{props.isEditingIngredient ? '编辑食材' : '新增食材'}</p>
            <h2>{props.isEditingIngredient ? '编辑食材信息' : '新增食材信息'}</h2>
            <p className="subtle">
              {props.isEditingIngredient
                ? '调整名称、分类、图片和备注后，可以直接保存食材信息。'
                : '填写基础信息、图片和备注后，就能继续加入库存。'}
            </p>
          </div>
          <Badge className="ingredients-create-page-badge">{props.isEditingIngredient ? '编辑食材' : '新增食材'}</Badge>
        </header>
      )}
      <form
        id={props.formId}
        className={showSideRail ? 'ingredients-create-layout' : 'ingredients-create-layout is-single-column'}
        onSubmit={props.onSubmit}
      >
        <div className="ingredients-create-editor-grid">
          <div className="ingredients-create-main">
            <section className="form-panel-section ingredients-create-section ingredients-create-basic-section">
              <div className="ingredients-create-form-stack">
                <label className="ingredients-create-name-field">
                  <div className="ingredients-editor-field-head">
                    <span className="ingredients-editor-field-label">
                      <span>食材名称</span>
                      <span className="ingredients-editor-req-dot" aria-hidden="true" />
                    </span>
                    {props.isEditingIngredient && props.ingredientForm.category ? (
                      <small className="ingredients-editor-field-hint">
                        {props.ingredientForm.category}
                        {props.ingredientForm.defaultStorage ? ` · ${props.ingredientForm.defaultStorage}` : ''}
                      </small>
                    ) : null}
                  </div>
                  <input
                    className="text-input"
                    placeholder="例如：鸡蛋、有机西红柿、生抽"
                    value={props.ingredientForm.name}
                    onChange={(event) => props.setIngredientForm({ ...props.ingredientForm, name: event.target.value })}
                  />
                </label>

                <div className="ingredients-category-field">
                  <div className="ingredients-editor-field-head">
                    <span className="ingredients-editor-field-label">分类</span>
                    <small className="ingredients-editor-field-hint ingredients-category-desktop-hint">
                      选择后自动匹配建议存放位置
                    </small>
                    <button
                      type="button"
                      className="ingredients-editor-inline-action ingredients-category-mobile-toggle"
                      aria-expanded={mobileCategoryExpanded}
                      onClick={() => setMobileCategoryExpanded((current) => !current)}
                    >
                      {mobileCategoryExpanded ? '收起为横滑' : `展开全部 (${totalCategoryCount})`}
                    </button>
                  </div>
                  <ScrollFadeStrip
                    className={
                      mobileCategoryExpanded
                        ? 'ingredients-category-strip-shell is-expanded'
                        : 'ingredients-category-strip-shell'
                    }
                    scrollerClassName={
                      mobileCategoryExpanded
                        ? 'ingredients-category-presets is-mobile-expanded'
                        : 'ingredients-category-presets'
                    }
                    aria-label="常见食材分类"
                  >
                    {props.ingredientVisibleCategoryPresets.map((item) => (
                      <button
                        key={item.label}
                        className={
                          !props.showIngredientCategoryCustomInput && props.ingredientForm.category === item.label
                            ? 'ingredients-category-chip active'
                            : 'ingredients-category-chip'
                        }
                        type="button"
                        onClick={() => {
                          props.setIngredientCustomCategoryOpen(false);
                          props.applyIngredientCategoryPreset(item.label);
                        }}
                      >
                        <span className="ingredients-category-chip-icon" aria-hidden="true">
                          <IngredientCategoryIcon name={item.icon} />
                        </span>
                        <span>{item.label}</span>
                      </button>
                    ))}
                    <button
                      className={props.showIngredientCategoryCustomInput ? 'ingredients-category-chip active' : 'ingredients-category-chip'}
                      type="button"
                      onClick={() => {
                        props.setIngredientCustomCategoryOpen(true);
                        props.setIngredientForm({ ...props.ingredientForm, category: '' });
                      }}
                    >
                      <span className="ingredients-category-chip-icon" aria-hidden="true">
                        <IngredientCategoryIcon name="custom" />
                      </span>
                      <span>自定义</span>
                    </button>
                  </ScrollFadeStrip>
                  {props.showIngredientCategoryCustomInput ? (
                    <input
                      className="text-input ingredients-category-custom-input"
                      placeholder="输入自定义分类名称"
                      value={props.ingredientCategoryIsVisiblePreset ? '' : props.ingredientForm.category}
                      onChange={(event) => props.setIngredientForm({ ...props.ingredientForm, category: event.target.value })}
                    />
                  ) : null}
                </div>

                <div className="ingredients-create-split-row">
                  <div className="ingredients-quantity-tracking-card">
                    <div className="ingredients-editor-field-head">
                      <span className="ingredients-editor-field-label">库存数量</span>
                      <small className="ingredients-editor-field-hint">调料可仅记有无</small>
                    </div>
                    <OptionChipGroup
                      ariaLabel="库存数量记录方式"
                      size="large"
                      className="ingredients-quantity-tracking-options"
                      options={[
                        { value: 'track_quantity', label: '记录数量' },
                        { value: 'not_track_quantity', label: '仅记有无' },
                      ]}
                      value={props.ingredientForm.quantityTrackingMode}
                      onChange={(value) =>
                        props.setIngredientForm({
                          ...props.ingredientForm,
                          quantityTrackingMode: value,
                          defaultLowStockThreshold:
                            value === 'not_track_quantity' ? '' : props.ingredientForm.defaultLowStockThreshold,
                        })
                      }
                    />
                  </div>

                  <div className="ingredients-restock-field-group ingredients-storage-field-group">
                    <div className="ingredients-editor-field-head">
                      <span className="ingredients-editor-field-label">默认存放位置</span>
                      <small className="ingredients-editor-field-hint">入库时预填</small>
                    </div>
                    <OptionChipGroup
                      ariaLabel="默认存放位置"
                      value={props.ingredientUsesCustomStorage ? '__custom__' : props.ingredientForm.defaultStorage}
                      options={[
                        ...INVENTORY_STORAGE_PRESETS.map((storage) => ({ value: storage, label: storage })),
                        { value: '__custom__', label: '自定义' },
                      ]}
                      className="ingredients-storage-chip-group"
                      onChange={(defaultStorage) =>
                        props.setIngredientForm({
                          ...props.ingredientForm,
                          defaultStorage: defaultStorage === '__custom__' ? '' : defaultStorage,
                        })
                      }
                    />
                    {props.ingredientUsesCustomStorage && (
                      <label className="ingredients-storage-custom-field">
                        <span>自定义位置</span>
                        <input
                          className="text-input"
                          placeholder="例如 阴凉柜"
                          value={props.ingredientForm.defaultStorage}
                          onChange={(event) => props.setIngredientForm({ ...props.ingredientForm, defaultStorage: event.target.value })}
                        />
                      </label>
                    )}
                  </div>
                </div>

                <div className="ingredients-restock-field-group ingredients-unit-field-group">
                  <div className="ingredients-editor-field-head">
                    <span className="ingredients-editor-field-label">常用单位</span>
                    <button
                      className="ingredients-editor-inline-action ingredients-unit-conversion-inline-toggle"
                      type="button"
                      onClick={() => props.setIngredientUnitAdvancedOpen(!props.ingredientUnitAdvancedOpen)}
                    >
                      {props.ingredientUnitAdvancedOpen ? '收起换算' : '更多单位与换算'}
                    </button>
                  </div>
                  <div className="ingredients-unit-selector-row">
                    <OptionChipGroup
                      ariaLabel="默认单位"
                      value={props.ingredientUsesCustomUnit ? '__custom__' : props.ingredientForm.defaultUnit}
                      options={[
                        ...visibleUnits.map((unit) => ({ value: unit, label: unit })),
                        { value: '__custom__', label: '自定义' },
                      ]}
                      className="ingredients-unit-option-group"
                      onChange={(defaultUnit) =>
                        props.setIngredientForm({
                          ...props.ingredientForm,
                          defaultUnit: defaultUnit === '__custom__' ? '' : defaultUnit,
                        })
                      }
                    />
                    {hiddenUnitCount > 0 ? (
                      <button
                        type="button"
                        className="ingredients-unit-more-toggle"
                        aria-expanded={unitsExpanded}
                        onClick={() => setUnitsExpanded((current) => !current)}
                      >
                        {unitsExpanded ? '收起' : `更多 +${hiddenUnitCount}`}
                      </button>
                    ) : null}
                  </div>
                  {props.ingredientUsesCustomUnit && (
                    <label className="ingredients-inline-custom-field">
                      <span>自定义单位</span>
                      <ComboboxField
                        ariaLabel="默认单位"
                        placeholder="选择或输入单位"
                        value={props.ingredientForm.defaultUnit}
                        options={props.ingredientUnitOptions.map((unit) => ({ value: unit, label: unit }))}
                        allowCustom
                        onChange={(defaultUnit) => props.setIngredientForm({ ...props.ingredientForm, defaultUnit: String(defaultUnit) })}
                      />
                    </label>
                  )}
                  {props.ingredientUnitAdvancedOpen && (
                    <section className="ingredients-unit-conversion-panel">
                      <div className="ingredients-unit-conversion-list">
                        {props.ingredientForm.unitConversions.length > 0 ? (
                          props.ingredientForm.unitConversions.map((entry) => (
                            <div key={entry.id} className="ingredients-unit-conversion-row">
                              <label>
                                <span>其他单位</span>
                                <input
                                  className="text-input"
                                  placeholder="例如 袋"
                                  value={entry.unit}
                                  onChange={(event) =>
                                    props.setIngredientForm({
                                      ...props.ingredientForm,
                                      unitConversions: props.ingredientForm.unitConversions.map((item) =>
                                        item.id === entry.id ? { ...item, unit: event.target.value } : item
                                      ),
                                    })
                                  }
                                />
                              </label>
                              <label>
                                <span>换算比例</span>
                                <input
                                  className="text-input"
                                  type="number"
                                  min="0.01"
                                  step="0.01"
                                  placeholder="500"
                                  value={entry.ratioToDefault}
                                  onChange={(event) =>
                                    props.setIngredientForm({
                                      ...props.ingredientForm,
                                      unitConversions: props.ingredientForm.unitConversions.map((item) =>
                                        item.id === entry.id ? { ...item, ratioToDefault: event.target.value } : item
                                      ),
                                    })
                                  }
                                />
                              </label>
                              <div className="ingredients-unit-conversion-preview">
                                <span>预览</span>
                                <strong>
                                  {normalizeIngredientUnit(entry.unit)
                                    ? `1 ${normalizeIngredientUnit(entry.unit)} = ${entry.ratioToDefault.trim() || '?'} ${props.trimmedIngredientUnit || '默认单位'}`
                                    : `1 其他单位 = ${entry.ratioToDefault.trim() || '?'} ${props.trimmedIngredientUnit || '默认单位'}`}
                                </strong>
                              </div>
                              <ActionButton
                                tone="tertiary"
                                size="compact"
                                type="button"
                                className="ingredients-unit-conversion-remove"
                                onClick={() =>
                                  props.setIngredientForm({
                                    ...props.ingredientForm,
                                    unitConversions: props.ingredientForm.unitConversions.filter((item) => item.id !== entry.id),
                                  })
                                }
                              >
                                移除
                              </ActionButton>
                            </div>
                          ))
                        ) : (
                          <div className="ingredients-create-rule-note ingredients-unit-conversion-empty">
                            <span>先用默认单位就够了</span>
                            <p>需要把“袋、盒、个”等包装单位换算成默认单位时，再在这里设置。</p>
                          </div>
                        )}
                        <ActionButton
                          tone="secondary"
                          size="compact"
                          type="button"
                          className="ingredients-unit-conversion-add"
                          onClick={() =>
                            props.setIngredientForm({
                              ...props.ingredientForm,
                              unitConversions: [...props.ingredientForm.unitConversions, createIngredientUnitConversionDraft()],
                            })
                          }
                        >
                          添加其他单位
                        </ActionButton>
                      </div>
                    </section>
                  )}
                </div>
              </div>
            </section>

            <section className="ingredients-create-rules-section">
              <button
                type="button"
                className="ingredients-create-rules-header"
                aria-expanded={restockRulesOpen}
                onClick={() => setRestockRulesOpen((current) => !current)}
              >
                <div className="ingredients-create-rules-header-copy">
                  <strong>补货默认值</strong>
                  <span>{restockRuleSummary}</span>
                </div>
                <span className="ingredients-create-rules-toggle">
                  {restockRulesOpen ? '收起设置' : '展开设置'}
                </span>
              </button>
              {restockRulesOpen ? (
                <div className="ingredients-create-rules-body">
                  <div className="ingredients-rule-row">
                    <div className="ingredients-rule-row-top">
                      <div className="ingredients-rule-row-copy">
                        <strong>默认保质期规则</strong>
                        <span>
                          {props.ingredientForm.defaultExpiryMode === 'days'
                            ? `入库时自动预填买后 ${props.ingredientDefaultExpiryRangeValue || 3} 天到期`
                            : props.ingredientForm.defaultExpiryMode === 'manual_date'
                              ? '入库时直接填写包装上的到期日'
                              : '入库时默认不设到期，不触发临期提醒'}
                        </span>
                      </div>
                      <OptionChipGroup
                        ariaLabel="默认保质期规则"
                        className="ingredients-rule-option-group is-three"
                        options={[
                          { value: 'none', label: '不设到期' },
                          { value: 'days', label: '买后天数' },
                          { value: 'manual_date', label: '包装到期' },
                        ]}
                        value={props.ingredientForm.defaultExpiryMode}
                        onChange={(value) =>
                          props.setIngredientForm({
                            ...props.ingredientForm,
                            defaultExpiryMode: value,
                            defaultExpiryDays: value === 'days' ? String(props.ingredientDefaultExpiryRangeValue || 3) : '',
                          })
                        }
                      />
                    </div>
                    {props.ingredientForm.defaultExpiryMode === 'days' ? (
                      <div className="ingredients-rule-detail-bar">
                        <div className="ingredients-rule-quick-chips" role="group" aria-label="常见保质天数">
                          {EXPIRY_DAY_QUICK_PRESETS.map((days) => (
                            <button
                              key={days}
                              type="button"
                              className={
                                props.ingredientDefaultExpiryRangeValue === days
                                  ? 'ingredients-rule-quick-chip is-active'
                                  : 'ingredients-rule-quick-chip'
                              }
                              onClick={() =>
                                props.setIngredientForm({ ...props.ingredientForm, defaultExpiryDays: String(days) })
                              }
                            >
                              {days} 天
                            </button>
                          ))}
                        </div>
                        <div className="ingredients-rule-stepper">
                          <button
                            type="button"
                            className="ingredients-rule-stepper-btn"
                            aria-label="减少保质天数"
                            disabled={props.ingredientDefaultExpiryRangeValue <= 1}
                            onClick={() => adjustExpiryDays(-1)}
                          >
                            −
                          </button>
                          <input
                            className="ingredients-rule-stepper-input"
                            type="number"
                            inputMode="numeric"
                            min={1}
                            max={365}
                            step={1}
                            aria-label="买后几天到期"
                            value={props.ingredientForm.defaultExpiryDays || String(props.ingredientDefaultExpiryRangeValue)}
                            onChange={(event) =>
                              props.setIngredientForm({ ...props.ingredientForm, defaultExpiryDays: event.target.value })
                            }
                          />
                          <span className="ingredients-rule-stepper-unit">天</span>
                          <button
                            type="button"
                            className="ingredients-rule-stepper-btn"
                            aria-label="增加保质天数"
                            disabled={props.ingredientDefaultExpiryRangeValue >= 365}
                            onClick={() => adjustExpiryDays(1)}
                          >
                            ＋
                          </button>
                        </div>
                      </div>
                    ) : null}
                  </div>

                  <div className="ingredients-rule-row">
                    <div className="ingredients-rule-row-top">
                      <div className="ingredients-rule-row-copy">
                        <strong>默认低库存提醒</strong>
                        <span>
                          {props.ingredientForm.quantityTrackingMode === 'not_track_quantity'
                            ? '当前为「仅记有无」，不按具体数量触发补货提醒'
                            : props.ingredientLowStockEnabled
                              ? `库存总量低于 ${formatNumericString(props.ingredientLowStockValue)} ${unitDisplay} 时提醒补货`
                              : '库存总量低于阈值时，食材库和提醒区会提示补货'}
                        </span>
                      </div>
                      {props.ingredientForm.quantityTrackingMode === 'not_track_quantity' ? (
                        <span className="ingredients-rule-disabled-pill">仅记有无不可用</span>
                      ) : (
                        <OptionChipGroup
                          ariaLabel="默认低库存提醒"
                          className="ingredients-rule-option-group is-two"
                          options={[
                            { value: 'off', label: '不提醒' },
                            { value: 'on', label: '设置提醒' },
                          ]}
                          value={props.ingredientLowStockEnabled ? 'on' : 'off'}
                          onChange={(value) =>
                            props.setIngredientForm({
                              ...props.ingredientForm,
                              defaultLowStockThreshold: value === 'on' ? formatNumericString(props.ingredientLowStockValue) : '',
                            })
                          }
                        />
                      )}
                    </div>
                    {props.ingredientForm.quantityTrackingMode !== 'not_track_quantity' && props.ingredientLowStockEnabled ? (
                      <div className="ingredients-rule-detail-bar">
                        <div className="ingredients-rule-quick-chips" role="group" aria-label="快捷低库存提醒值">
                          {lowStockQuickValues.map((value) => (
                            <button
                              key={value}
                              type="button"
                              className={
                                props.ingredientLowStockValue === value
                                  ? 'ingredients-rule-quick-chip is-active'
                                  : 'ingredients-rule-quick-chip'
                              }
                              onClick={() =>
                                props.setIngredientForm({
                                  ...props.ingredientForm,
                                  defaultLowStockThreshold: formatNumericString(value),
                                })
                              }
                            >
                              {formatNumericString(value)} {unitDisplay}
                            </button>
                          ))}
                        </div>
                        <div className="ingredients-rule-stepper">
                          <button
                            type="button"
                            className="ingredients-rule-stepper-btn"
                            aria-label="减少低库存提醒值"
                            disabled={props.ingredientLowStockValue <= props.ingredientLowStockStep}
                            onClick={() => adjustLowStockValue(-1)}
                          >
                            −
                          </button>
                          <input
                            className="ingredients-rule-stepper-input"
                            type="number"
                            inputMode="decimal"
                            min={props.ingredientLowStockStep}
                            step={props.ingredientLowStockStep}
                            aria-label="低库存提醒值"
                            value={props.ingredientForm.defaultLowStockThreshold}
                            onChange={(event) =>
                              props.setIngredientForm({
                                ...props.ingredientForm,
                                defaultLowStockThreshold: event.target.value,
                              })
                            }
                          />
                          <span className="ingredients-rule-stepper-unit">{unitDisplay}</span>
                          <button
                            type="button"
                            className="ingredients-rule-stepper-btn"
                            aria-label="增加低库存提醒值"
                            onClick={() => adjustLowStockValue(1)}
                          >
                            ＋
                          </button>
                        </div>
                      </div>
                    ) : null}
                  </div>
                </div>
              ) : null}
            </section>
          </div>

          <aside className="ingredients-create-companion">
            <div className="ingredients-create-companion-section ingredients-create-media-section">
              <ImageComposer
                title="食材图片"
                value={props.ingredientForm.images}
                previewLabel={props.ingredientForm.name || '食材'}
                onUpload={props.onUploadImage}
                onGenerate={props.onGenerateImage}
                onReset={props.onResetImage}
                isGenerating={props.ingredientImageState.isGenerating}
                errorMessage={props.ingredientImageState.errorMessage}
                variant="workspace-inline"
              />
            </div>

            <section className="ingredients-create-companion-section ingredients-create-notes-section">
              <div className="ingredients-editor-field-head">
                <span className="ingredients-editor-field-label">备注</span>
                <small className="ingredients-editor-field-hint">选填</small>
              </div>
              <textarea
                className="text-input"
                aria-label="补充说明"
                placeholder="请输入补充说明（可选）"
                rows={4}
                value={props.ingredientForm.notes}
                onChange={(event) => props.setIngredientForm({ ...props.ingredientForm, notes: event.target.value })}
              />
            </section>
          </aside>

          {props.isEditingIngredient && props.onTriggerDelete ? (
            <div className="ingredients-create-danger-wrap">
              <EntityDeletionDangerZone
                title="删除食材"
                description="若无历史库存或菜谱引用将彻底删除；有历史记录时可改为归档隐藏，随时在「我的家庭 → 已归档条目」中恢复。"
                actionLabel="删除食材"
                disabled={Boolean(
                  props.isCreatingIngredient || props.isUpdatingIngredient || props.isDeletingIngredient,
                )}
                isLoading={Boolean(props.isDeletingIngredient)}
                onTrigger={props.onTriggerDelete}
              />
            </div>
          ) : null}
        </div>

        {showSideRail ? (
          <aside className="ingredients-create-side">
            <section className="form-panel-section ingredients-create-side-panel ingredients-create-action-rail">
              <div className="ingredients-create-rail-head">
                <div className="ingredients-create-rail-copy">
                  <p className="eyebrow">信息摘要</p>
                  <h3>{props.isEditingIngredient ? '准备保存这次修改' : '准备保存食材信息'}</h3>
                  <p className="subtle">
                    {props.isEditingIngredient ? '保存后会回到详情页，也可以继续加入新的库存。' : '填写完成后可直接保存，也可以继续加入库存。'}
                  </p>
                </div>
              </div>

              <div className="ingredients-create-preview-card">
                {props.ingredientPreviewImage?.url ? (
                  <MediaWithPlaceholder
                    src={resolveAssetUrl(props.ingredientPreviewImage.url)}
                    alt={props.ingredientForm.name || '食材图片'}
                  />
                ) : (
                  <div className="ingredients-create-preview-placeholder">
                    {props.renderIcon('image')}
                    <span>还没有图片</span>
                  </div>
                )}
              </div>

              <div className="ingredients-create-summary-list">
                {props.createSummaryItems.map((item) => (
                  <div key={item.label} className="ingredients-create-summary-row">
                    <span>{item.label}</span>
                    <strong title={item.value}>{item.value}</strong>
                  </div>
                ))}
              </div>

              <div className="ingredients-create-progress">
                <p className="ingredients-create-progress-title">填写进度</p>
                <div className="ingredients-create-progress-list">
                  {props.createChecklistItems.map((item) => (
                    <div
                      key={item.label}
                      className={
                        item.done
                          ? 'ingredients-create-progress-item is-done'
                          : item.optional
                            ? 'ingredients-create-progress-item is-optional'
                            : 'ingredients-create-progress-item'
                      }
                    >
                      <span className="ingredients-create-progress-indicator" aria-hidden="true" />
                      <span>{item.label}</span>
                    </div>
                  ))}
                </div>
              </div>

              <div className="ingredients-create-footer ingredients-create-footer-rail">
                <button className="solid-button" type="submit" disabled={!props.createCanSubmit}>
                  {props.isCreatingIngredient || props.isUpdatingIngredient
                    ? '保存中…'
                    : props.isEditingIngredient
                        ? '保存修改并加入库存'
                        : '保存并加入库存'}
                </button>
                <button className="ghost-button" type="button" disabled={!props.createCanSubmit} onClick={props.onSaveWithoutRestock}>
                  {props.isCreatingIngredient || props.isUpdatingIngredient
                    ? '保存中…'
                    : props.isEditingIngredient
                        ? '仅保存修改'
                        : '仅保存信息'}
                </button>
                <button className="ingredients-create-link-button" type="button" onClick={props.onBack}>
                  {props.isEditingIngredient ? '返回详情' : '返回食材库'}
                </button>
              </div>
            </section>
          </aside>
        ) : null}
      </form>
    </WorkspaceSubpageShell>
  );

  const draft = props.trackingTransitionDraft ?? null;
  const transitionBusy = Boolean(props.trackingTransitionBusy);
  const toPresence = draft?.targetMode === 'not_track_quantity';
  const presence = draft?.presenceResolution;
  const exact = draft?.exactResolution;

  const trackingTransitionDialog = draft ? (
    <WorkspaceOverlayFrame
      portal
      rootClassName="ingredient-workspace-overlay-root ingredients-tracking-transition-root"
      busy={transitionBusy}
      closeOnBackdrop={!transitionBusy}
      onClose={() => {
        if (!transitionBusy) props.onCancelTrackingTransition?.();
      }}
    >
      <WorkspaceModal
        eyebrow="库存数量"
        title={toPresence ? '切换为只记录库存状态' : '切换为记录具体数量'}
        description={
          toPresence
            ? '切换后只记录家里是否有这项食材。历史库存会保留，但不再计入当前库存。'
            : '切换后按每次补充记录具体数量。请确认家里目前没有库存，或填写实际库存。'
        }
        closeLabel="关闭"
        closeAriaLabel="关闭库存模式切换弹窗"
        busy={transitionBusy}
        className="ingredients-tracking-transition-modal"
        onClose={() => {
          if (!transitionBusy) props.onCancelTrackingTransition?.();
        }}
        footerActions={
          <FormActions
            primaryLabel={transitionBusy ? '切换中…' : '确认切换'}
            secondaryLabel="取消"
            isSubmitting={transitionBusy}
            onPrimary={() => props.onConfirmTrackingTransition?.()}
            onSecondary={() => props.onCancelTrackingTransition?.()}
          />
        }
      >
        <div className="ingredients-tracking-transition-body">
          {toPresence && presence ? (
            <>
              <div className="ingredients-restock-field-group">
                <div className="ingredients-restock-field-head">
                  <span>当前家里情况</span>
                  <p className="subtle">选择一个状态后，才会记录为已确认。</p>
                </div>
                <OptionChipGroup
                  ariaLabel="库存状态"
                  options={[
                    { value: 'present_unknown', label: '有库存' },
                    { value: 'low', label: '少量' },
                    { value: 'sufficient', label: '充足' },
                    { value: 'absent', label: '没有库存' },
                  ]}
                  value={presence.availability_level}
                  onChange={(value) =>
                    props.onUpdatePresenceResolution?.({
                      availability_level: value as InventoryAvailabilityLevel,
                      mark_inventory_confirmed: true,
                    })
                  }
                />
              </div>
              {presence.availability_level !== 'absent' ? (
                <div className="form-grid compact-grid">
                  <label>
                    <span>存放位置</span>
                    <input
                      className="text-input"
                      value={presence.storage_location || ''}
                      disabled={transitionBusy}
                      onChange={(event) =>
                        props.onUpdatePresenceResolution?.({
                          storage_location: event.target.value,
                          mark_inventory_confirmed: true,
                        })
                      }
                    />
                  </label>
                  <div className="ingredients-editor-date-field">
                    <span>库存状态</span>
                    <DropdownSelect
                      ariaLabel="库存状态"
                      placeholder="选择库存状态"
                      value={presence.inventory_status}
                      disabled={transitionBusy}
                      options={INVENTORY_STATUS_OPTIONS}
                      onChange={(inventoryStatus) =>
                        props.onUpdatePresenceResolution?.({
                          inventory_status: inventoryStatus as InventoryStatus,
                          mark_inventory_confirmed: true,
                        })
                      }
                    />
                  </div>
                  <div className="ingredients-editor-date-field">
                    <span>采购日</span>
                    <DatePickerField
                      ariaLabel="采购日"
                      allowClear
                      value={presence.purchase_date || ''}
                      disabled={transitionBusy}
                      onChange={(purchaseDate) =>
                        props.onUpdatePresenceResolution?.({
                          purchase_date: purchaseDate || null,
                          mark_inventory_confirmed: true,
                        })
                      }
                    />
                  </div>
                  <div className="ingredients-editor-date-field">
                    <span>到期日</span>
                    <DatePickerField
                      ariaLabel="到期日"
                      allowClear
                      value={presence.expiry_date || ''}
                      disabled={transitionBusy}
                      onChange={(expiryDate) =>
                        props.onUpdatePresenceResolution?.({
                          expiry_date: expiryDate || null,
                          mark_inventory_confirmed: true,
                        })
                      }
                    />
                  </div>
                </div>
              ) : (
                <div className="ingredients-create-rule-note">
                  <span>没有库存</span>
                  <p>确认后会清空当前记录的存放位置和日期，历史库存仍会保留。</p>
                </div>
              )}
            </>
          ) : null}

          {!toPresence && exact ? (
            <>
              <div className="ingredients-restock-field-group">
                <div className="ingredients-restock-field-head">
                  <span>切换后的库存状态</span>
                  <p className="subtle">请确认当前是否有库存，再选择对应的状态。</p>
                </div>
                <OptionChipGroup
                  ariaLabel="切换后的库存状态"
                  options={[
                    { value: 'absent', label: '当前没有库存' },
                    { value: 'stock', label: '加入实际库存' },
                  ]}
                  value={exact.confirm_absent ? 'absent' : 'stock'}
                  onChange={(value) =>
                    props.onUpdateExactResolution?.({
                      confirm_absent: value === 'absent',
                    })
                  }
                />
              </div>
              {!exact.confirm_absent ? (
                <div className="form-grid compact-grid">
                  <label>
                    <span>数量</span>
                    <input
                      className="text-input"
                      type="number"
                      min="0.01"
                      step="0.01"
                      value={exact.quantity ?? ''}
                      disabled={transitionBusy}
                      onChange={(event) =>
                        props.onUpdateExactResolution?.({
                          quantity: event.target.value ? Number(event.target.value) : null,
                        })
                      }
                    />
                  </label>
                  <label>
                    <span>单位</span>
                    <input
                      className="text-input"
                      value={exact.unit || ''}
                      disabled={transitionBusy}
                      onChange={(event) => props.onUpdateExactResolution?.({ unit: event.target.value })}
                    />
                  </label>
                  <div className="ingredients-editor-date-field">
                    <span>库存状态</span>
                    <DropdownSelect
                      ariaLabel="库存状态"
                      placeholder="选择库存状态"
                      value={exact.inventory_status || 'fresh'}
                      disabled={transitionBusy}
                      options={INVENTORY_STATUS_OPTIONS}
                      onChange={(inventoryStatus) =>
                        props.onUpdateExactResolution?.({
                          inventory_status: inventoryStatus as InventoryStatus,
                        })
                      }
                    />
                  </div>
                  <div className="ingredients-editor-date-field">
                    <span>采购日</span>
                    <DatePickerField
                      ariaLabel="采购日"
                      allowClear
                      value={exact.purchase_date || ''}
                      disabled={transitionBusy}
                      onChange={(purchaseDate) =>
                        props.onUpdateExactResolution?.({
                          purchase_date: purchaseDate || null,
                        })
                      }
                    />
                  </div>
                  <label>
                    <span>存放位置</span>
                    <input
                      className="text-input"
                      value={exact.storage_location || ''}
                      disabled={transitionBusy}
                      onChange={(event) =>
                        props.onUpdateExactResolution?.({
                          storage_location: event.target.value,
                        })
                      }
                    />
                  </label>
                  <div className="ingredients-editor-date-field">
                    <span>到期日</span>
                    <DatePickerField
                      ariaLabel="到期日"
                      allowClear
                      value={exact.expiry_date || ''}
                      disabled={transitionBusy}
                      onChange={(expiryDate) =>
                        props.onUpdateExactResolution?.({
                          expiry_date: expiryDate || null,
                        })
                      }
                    />
                  </div>
                </div>
              ) : (
                <div className="ingredients-create-rule-note">
                  <span>确认没有库存</span>
                  <p>确认没有库存后，不会新增库存；当前库存状态会清空。</p>
                </div>
              )}
            </>
          ) : null}

          {props.trackingTransitionError ? (
            <p className="form-error" role="alert">
              {props.trackingTransitionError}
            </p>
          ) : null}
        </div>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>
  ) : null;

  const content = props.embedded
    ? <div className="ingredients-create-embedded">{editorContent}</div>
    : editorContent;

  return (
    <>
      {content}
      {trackingTransitionDialog}
    </>
  );
}
