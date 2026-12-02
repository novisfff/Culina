import type { Dispatch, FormEventHandler, SetStateAction } from 'react';
import type { FoodType, MealType, Recipe } from '../../api/types/food';
import { FOOD_TYPE_LABELS } from '../../lib/ui';
import { INVENTORY_STORAGE_PRESETS } from '../ingredients/ingredientWorkspaceForms';
import { ActionButton, Badge, ImageComposer, StarRatingInput, WorkspaceSubpageHeader, WorkspaceSubpageShell } from '../ui-kit';
import {
  FOOD_CREATE_TYPE_DETAILS,
  FOOD_CREATE_TYPE_OPTIONS,
  MEAL_OPTIONS,
} from './FoodWorkspaceOptions';
import type { FoodFormState } from './FoodWorkspaceModel';
import { FoodUiIcon } from './FoodWorkspacePrimitives';
import type { ImageGenerationUiState } from '../../hooks/useImageComposer';
import {
  FoodEditorCompletion,
  FoodEditorRecipeSummary,
  type FoodEditorCompletionItem,
} from './FoodEditorSections';

type EditorProfile = {
  title: string;
  description: string;
};

type Props = {
  availableSceneTagOptions: string[];
  canSubmit: boolean;
  completionItems: FoodEditorCompletionItem[];
  completionPercent: number;
  currentRecipe?: Recipe | null;
  editorProfile: EditorProfile;
  editorRecipeCover?: string;
  editorRecipeMeta: string;
  form: FoodFormState;
  isSavingFood?: boolean;
  isSceneTagPickerOpen: boolean;
  isSelfMade: boolean;
  isUpdatingScene?: boolean;
  newSceneTagName: string;
  sceneTags: string[];
  view: 'create' | 'edit';
  imageState: ImageGenerationUiState;
  embedded?: boolean;
  formId?: string;
  showActions?: boolean;
  submitLabel?: string;
  onAddSceneTag: (tag: string) => void;
  onBack: () => void;
  onCreateAndAddSceneTag: () => void;
  onFormChange: Dispatch<SetStateAction<FoodFormState>>;
  onGenerateImage: (mode: 'reference' | 'text') => void;
  onEditRecipe: () => void;
  onRemoveSceneTag: (tag: string) => void;
  onResetImage: () => void;
  onSceneTagPickerToggle: () => void;
  onSubmit: FormEventHandler<HTMLFormElement>;
  onToggleMealType: (mealType: MealType, checked: boolean) => void;
  onUploadImage: (files: FileList | null) => void;
  resolveAssetUrl: (url: string) => string;
  setNewSceneTagName: (value: string) => void;
};

function normalizeFormFoodType(foodType: FoodType): Exclude<FoodType, 'packaged'> {
  return foodType === 'packaged' ? 'readyMade' : foodType;
}

function isOutsideType(foodType: FoodType) {
  const normalizedType = normalizeFormFoodType(foodType);
  return normalizedType === 'takeout' || normalizedType === 'diningOut';
}

function isReadyLikeType(foodType: FoodType) {
  const normalizedType = normalizeFormFoodType(foodType);
  return normalizedType === 'readyMade' || normalizedType === 'instant';
}

function storageLocationForType(foodType: FoodType, currentValue: string) {
  return isReadyLikeType(foodType) ? currentValue || '常温' : '';
}

export function FoodEditorForm(props: Props) {
  const showTypeGrid = props.view === 'create' || !props.isSelfMade;
  const showActions = props.showActions ?? !props.embedded;
  const typeOptions = props.view === 'create'
    ? FOOD_CREATE_TYPE_OPTIONS
    : FOOD_CREATE_TYPE_OPTIONS.filter((item) => item.value !== 'selfMade');
  const identityTitle = props.isSelfMade
    ? props.view === 'create'
      ? '请先选择类型，再补充菜谱'
      : '菜谱'
    : '请先选择类型，再填写名称';
  const editorContent = (
    <WorkspaceSubpageShell className="food-editor-shell">
      {!props.embedded && (
        <WorkspaceSubpageHeader
          eyebrow="食物"
          title={props.view === 'create' ? '新增食物' : '编辑食物'}
          description={props.isSelfMade ? '家常菜的名称、主图、用料和步骤都可以在这里补充。' : '补充来源、价格、评分或默认库存配置，方便下次继续安排。'}
          backLabel="返回食物库"
          onBack={props.onBack}
          meta={<Badge>{FOOD_TYPE_LABELS[props.form.type]}</Badge>}
          variant="compact"
        />
      )}
        <form id={props.formId ?? 'food-editor-form'} className="food-editor-layout" onSubmit={props.onSubmit}>
          <section className="food-editor-main">
            <div className="food-form-panel food-editor-identity-panel">
              <div className="section-mini-title">{identityTitle}</div>
              {showTypeGrid && (
                <div className="food-type-grid">
                  {typeOptions.map((item) => {
                    const detail = FOOD_CREATE_TYPE_DETAILS[item.value];
                    return (
                      <button
                        key={item.value}
                        className={props.form.type === item.value ? 'food-type-card active' : 'food-type-card'}
                        type="button"
                        onClick={() => props.onFormChange({
                          ...props.form,
                          type: item.value,
                          category: '',
                          defaultStorage: storageLocationForType(item.value, props.form.defaultStorage),
                        })}
                      >
                        <span className="food-type-card-icon">{detail && <FoodUiIcon name={detail.icon} />}</span>
                        <span className="food-type-card-copy">
                          <strong>{item.label}</strong>
                          <small>{detail?.description}</small>
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}
              {props.isSelfMade ? (
                <FoodEditorRecipeSummary
                  completionPercent={props.completionPercent}
                  coverUrl={props.editorRecipeCover}
                  description={props.currentRecipe
                    ? '名称、主图、用料和步骤统一记录在这份菜谱中。'
                    : '先补一份家常菜谱，保存后会自动出现在食物库。'}
                  hasRecipe={Boolean(props.currentRecipe)}
                  meta={props.editorRecipeMeta}
                  onEditRecipe={props.onEditRecipe}
                  resolveAssetUrl={props.resolveAssetUrl}
                  title={props.currentRecipe?.title || props.form.name || '还没有菜谱'}
                />
              ) : (
                <div className="form-grid nested-grid food-name-grid">
                  <label>
                    <span>食物名称</span>
                    <input className="text-input" placeholder="例如：公司楼下牛肉饭、全家饭团" value={props.form.name} onChange={(event) => props.onFormChange({ ...props.form, name: event.target.value })} />
                  </label>
                </div>
              )}
            </div>

            {!props.isSelfMade && (
              <ImageComposer
                title="食物图片"
                value={props.form.images}
                previewLabel={props.form.name || props.currentRecipe?.title || '食物'}
                onUpload={props.onUploadImage}
                onGenerate={props.onGenerateImage}
                onReset={props.onResetImage}
                isGenerating={props.imageState.isGenerating}
                errorMessage={props.imageState.errorMessage}
                variant="workspace-inline"
              />
            )}

            {!props.isSelfMade && (
              <div className={isOutsideType(props.form.type) ? 'food-form-panel food-editor-focus-panel food-editor-repurchase-panel' : 'food-form-panel food-editor-focus-panel'}>
                  <div className="food-editor-focus-head">
                    <div>
                      <div className="section-mini-title">{props.editorProfile.title}</div>
                      <p className="subtle">{props.editorProfile.description}</p>
                    </div>
                    <Badge>{FOOD_TYPE_LABELS[normalizeFormFoodType(props.form.type)]}</Badge>
                  </div>
                  <div className={isOutsideType(props.form.type) ? 'food-repurchase-panel-grid' : 'form-grid nested-grid'}>
                    <label>
                      <span>{isOutsideType(props.form.type) ? (props.form.type === 'takeout' ? '店铺' : '餐厅') : '品牌 / 来源'}</span>
                      <input className="text-input" placeholder={isOutsideType(props.form.type) ? (props.form.type === 'takeout' ? '例如：麦当劳、常点轻食店' : '例如：楼下日料店') : '例如：品牌或来源'} value={props.form.sourceName} onChange={(event) => props.onFormChange({ ...props.form, sourceName: event.target.value })} />
                    </label>
                    <label>
                      <span>{isOutsideType(props.form.type) ? '平台 / 位置' : '购买渠道'}</span>
                      <input className="text-input" placeholder={isOutsideType(props.form.type) ? (props.form.type === 'takeout' ? '例如：美团、饿了么' : '例如：商场、街区') : '例如：超市、便利店'} value={props.form.purchaseSource} onChange={(event) => props.onFormChange({ ...props.form, purchaseSource: event.target.value })} />
                    </label>
                    {isOutsideType(props.form.type) && (
                      <>
                        <label>
                          <span>价格 / 人均</span>
                          <input className="text-input" type="number" min="0" step="0.01" placeholder="例如：38" value={props.form.price} onChange={(event) => props.onFormChange({ ...props.form, price: event.target.value })} />
                        </label>
                        <label>
                          <span>评分</span>
                          <StarRatingInput value={props.form.rating} onChange={(rating) => props.onFormChange((current) => ({ ...current, rating }))} />
                        </label>
                        <div className="food-repurchase-choice-field">
                          <span>还想再吃吗</span>
                          <div className="food-repurchase-choice-group" role="radiogroup" aria-label="还想再吃吗">
                            {[
                              { value: 'unknown', label: '还没有选择' },
                              { value: 'yes', label: '想再吃' },
                              { value: 'no', label: '近期不想再吃' },
                            ].map((item) => (
                              <button
                                key={item.value}
                                className={props.form.repurchase === item.value ? 'active' : ''}
                                type="button"
                                role="radio"
                                aria-checked={props.form.repurchase === item.value}
                                onClick={() => props.onFormChange((current) => ({ ...current, repurchase: item.value as FoodFormState['repurchase'] }))}
                              >
                                {item.label}
                              </button>
                            ))}
                          </div>
                        </div>
                      </>
                    )}
                    {isReadyLikeType(props.form.type) && (
                      <>
                        <label>
                          <span>默认单位</span>
                          <input
                            className="text-input"
                            placeholder="例如：盒、袋、瓶、份"
                            value={props.form.defaultUnit}
                            onChange={(event) => props.onFormChange({ ...props.form, defaultUnit: event.target.value })}
                          />
                        </label>
                        <label>
                          <span>默认低库存提醒</span>
                          <input
                            className="text-input"
                            type="number"
                            min="0.01"
                            step="any"
                            placeholder="例如：2（可选）"
                            value={props.form.defaultLowStockThreshold}
                            onChange={(event) => props.onFormChange({ ...props.form, defaultLowStockThreshold: event.target.value })}
                          />
                        </label>
                        {props.form.unitConversions.length > 0 ? (
                          <div className="workspace-inline-note span-two" role="note">
                            已配置单位换算：
                            {props.form.unitConversions
                              .map((entry) => `1 ${entry.unit} = ${entry.ratio_to_default} ${props.form.defaultUnit.trim() || '主单位'}`)
                              .join('、')}
                            。修改默认单位时不可清空或与换算单位重名。
                          </div>
                        ) : null}
                        <div className="food-repurchase-choice-field food-storage-choice-field span-two">
                          <span>默认存放位置</span>
                          <div className="food-repurchase-choice-group" role="radiogroup" aria-label="默认存放位置">
                            <button
                              className={!props.form.defaultStorage.trim() ? 'active' : ''}
                              type="button"
                              role="radio"
                              aria-checked={!props.form.defaultStorage.trim()}
                              onClick={() => props.onFormChange((current) => ({ ...current, defaultStorage: '' }))}
                            >
                              未设置
                            </button>
                            {INVENTORY_STORAGE_PRESETS.map((storage) => (
                              <button
                                key={storage}
                                className={props.form.defaultStorage.trim() === storage ? 'active' : ''}
                                type="button"
                                role="radio"
                                aria-checked={props.form.defaultStorage.trim() === storage}
                                onClick={() => props.onFormChange((current) => ({ ...current, defaultStorage: storage }))}
                              >
                                {storage}
                              </button>
                            ))}
                          </div>
                        </div>
                        <div className="workspace-inline-note span-two" role="note">
                          当前库存数量与到期批次统一在库存页入库、消耗或盘点管理。
                        </div>
                      </>
                    )}
                  </div>
              </div>
            )}

            <div className="food-form-panel food-editor-usage-panel">
              <div className="section-mini-title">{props.isSelfMade ? '如何使用这道菜' : '如何使用这份食物'}</div>
              <div className="food-editor-meta-grid">
                <section className="food-editor-meta-card food-editor-meal-card">
                  <div className="food-editor-field-head">
                    <span>适合餐别</span>
                    <small>可多选，用于推荐和筛选</small>
                  </div>
                  <div className="food-meal-checks">
                    {MEAL_OPTIONS.map((item) => (
                      <label key={item.value} className="food-check-pill">
                        <input
                          type="checkbox"
                          checked={props.form.suitableMealTypes.includes(item.value)}
                          onChange={(event) => props.onToggleMealType(item.value, event.target.checked)}
                        />
                        <FoodUiIcon name={item.value === 'dinner' ? 'moon' : item.value === 'snack' ? 'bowl' : 'sun'} />
                        <span>{item.label}</span>
                      </label>
                    ))}
                  </div>
                </section>

                <section className="food-editor-meta-card food-editor-tag-card">
                  <div className="food-editor-field-head">
                    <span>场景标签</span>
                    <small>比如家常菜、快手菜、工作日午餐</small>
                  </div>
                  <div className="food-editor-tag-stack">
                    <div className="food-editor-scene-tags">
                      {props.sceneTags.map((tag) => (
                        <button key={tag} type="button" onClick={() => props.onRemoveSceneTag(tag)}>
                          {tag}
                          <span>×</span>
                        </button>
                      ))}
                      <button className="food-editor-add-tag" type="button" onClick={props.onSceneTagPickerToggle}>
                        <FoodUiIcon name="plus" />
                        添加标签
                      </button>
                    </div>
                    {props.isSceneTagPickerOpen && (
                      <div className="food-scene-tag-picker">
                        <div className="food-scene-tag-picker-head">
                          <strong>选择已有标签</strong>
                          <span>{props.availableSceneTagOptions.length > 0 ? '点击后加入当前食物' : '已有标签都已选中'}</span>
                        </div>
                        {props.availableSceneTagOptions.length > 0 ? (
                          <div className="food-scene-tag-options">
                            {props.availableSceneTagOptions.map((tag) => (
                              <button key={tag} type="button" onClick={() => props.onAddSceneTag(tag)}>
                                {tag}
                              </button>
                            ))}
                          </div>
                        ) : (
                          <p className="food-scene-tag-empty">还没有可选标签，可以新增一个标签。</p>
                        )}
                        <div className="food-scene-tag-create">
                          <input className="text-input" value={props.newSceneTagName} placeholder="新增标签，例如：周末轻食" onChange={(event) => props.setNewSceneTagName(event.target.value)} />
                          <ActionButton tone="secondary" size="compact" type="button" disabled={props.isUpdatingScene || !props.newSceneTagName.trim()} onClick={props.onCreateAndAddSceneTag}>
                            创建并添加
                          </ActionButton>
                        </div>
                      </div>
                    )}
                  </div>
                </section>

                <label className="food-editor-meta-card food-editor-favorite-row">
                  <div className="food-editor-field-head">
                    <span>加入收藏</span>
                    <small>收藏后可在食物库快速找到</small>
                  </div>
                  <input type="checkbox" checked={props.form.favorite} onChange={(event) => props.onFormChange({ ...props.form, favorite: event.target.checked })} />
                  <i aria-hidden="true" />
                </label>
              </div>
            </div>

            <div className="food-form-panel food-editor-notes-panel">
              <div className="section-mini-title">家庭备注</div>
              <div className="food-editor-notes-grid">
                <section className="food-editor-meta-card food-editor-routine-note-card">
                  <div className="food-editor-field-head">
                    <span>常用备注</span>
                    <small>供家人参考，也方便下次选择</small>
                  </div>
                  <div className="food-editor-note-input">
                    <input className="text-input" maxLength={50} value={props.form.routineNote} placeholder="例如：孩子也能吃、适合减脂、少油少盐" onChange={(event) => props.onFormChange({ ...props.form, routineNote: event.target.value })} />
                    <small>{props.form.routineNote.length}/50</small>
                  </div>
                </section>

                <section className="food-editor-meta-card food-editor-detail-card">
                  <div className="food-editor-field-head">
                    <span>详细备注</span>
                    <small>补充口味、保存方式、复热提醒等</small>
                  </div>
                  <div className="food-editor-note-input">
                    <textarea className="text-input" maxLength={200} rows={3} value={props.form.notes} onChange={(event) => props.onFormChange({ ...props.form, notes: event.target.value })} />
                    <small>{props.form.notes.length}/200</small>
                  </div>
                </section>
              </div>
            </div>
          </section>

          <aside className="food-editor-side">
            <div className="food-editor-summary sticky-panel">
              <h3>保存前检查</h3>
              <p className="subtle">{props.isSelfMade ? '菜谱名称、主图和用料会自动带入，无需重复填写。' : '保存后可从卡片直接加入今天的餐食计划。'}</p>
              {props.isSelfMade && !props.form.recipeId && <div className="workspace-inline-note">先补一份菜谱和用料，保存后会自动出现在食物库。</div>}
              <FoodEditorCompletion
                completionItems={props.completionItems}
                completionPercent={props.completionPercent}
              />
              {showActions && (
                <div className="workspace-rail-actions">
                  <ActionButton tone="primary" type="submit" disabled={!props.canSubmit}>
                    <FoodUiIcon name="save" />
                    <span>{props.isSavingFood ? '保存中…' : props.submitLabel ?? (props.view === 'create' ? '保存食物' : '保存修改')}</span>
                  </ActionButton>
                  <ActionButton tone="secondary" type="button" onClick={props.onBack} disabled={props.isSavingFood}>
                    <FoodUiIcon name="arrowLeft" />
                    <span>返回食物库</span>
                  </ActionButton>
                </div>
              )}
            </div>
          </aside>
      </form>
    </WorkspaceSubpageShell>
  );

  return props.embedded
    ? <div className="food-editor-embedded">{editorContent}</div>
    : <main className="food-workspace">{editorContent}</main>;
}
