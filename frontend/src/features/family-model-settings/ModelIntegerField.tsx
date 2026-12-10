import { useEffect, useId, useState } from 'react';

type RequiredIntegerFieldProps = {
  label: string;
  value: number;
  min?: number;
  max: number;
  placeholder?: string;
  disabled: boolean;
  hint?: string;
  allowEmpty?: false;
  onChange: (value: number) => void;
  onValidityChange: (valid: boolean) => void;
};

type OptionalIntegerFieldProps = {
  label: string;
  value: number | null;
  min?: number;
  max: number;
  placeholder?: string;
  disabled: boolean;
  hint?: string;
  allowEmpty: true;
  onChange: (value: number | null) => void;
  onValidityChange: (valid: boolean) => void;
};

export type ModelIntegerFieldProps = RequiredIntegerFieldProps | OptionalIntegerFieldProps;

function formatValue(value: number | null): string {
  return value === null ? '' : String(value);
}

function isValidIntegerText(text: string, min: number, max: number, allowEmpty: boolean): boolean {
  const trimmed = text.trim();
  if (trimmed === '') return allowEmpty;
  if (!/^\d+$/.test(trimmed)) return false;
  const parsed = Number(trimmed);
  return parsed >= min && parsed <= max;
}

/** Keep incomplete edits local so clearing a field never saves a different value. */
export function ModelIntegerField(props: ModelIntegerFieldProps) {
  const min = props.min ?? 1;
  const allowEmpty = props.allowEmpty === true;
  const [text, setText] = useState(() => formatValue(props.value));
  const id = useId();

  useEffect(() => {
    setText(formatValue(props.value));
  }, [props.value]);

  const valid = isValidIntegerText(text, min, props.max, allowEmpty);

  return (
    <label className="family-model-settings-field">
      <span>{props.label}</span>
      <input
        aria-label={props.label}
        type="text"
        inputMode="numeric"
        value={text}
        placeholder={props.placeholder}
        disabled={props.disabled}
        aria-invalid={!valid}
        aria-describedby={[!valid ? id : '', props.hint ? `${id}-hint` : ''].filter(Boolean).join(' ') || undefined}
        onChange={(event) => {
          const next = event.target.value;
          setText(next);
          props.onValidityChange(isValidIntegerText(next, min, props.max, allowEmpty));
        }}
        onBlur={() => {
          if (!valid) return;
          const trimmed = text.trim();
          if (trimmed === '') {
            if (allowEmpty && props.value !== null) {
              props.onChange(null);
            }
            return;
          }
          const parsed = Number(trimmed);
          if (parsed !== props.value) {
            if (allowEmpty) {
              props.onChange(parsed);
            } else {
              props.onChange(parsed);
            }
          }
        }}
      />
      {props.hint ? <small id={`${id}-hint`}>{props.hint}</small> : null}
      {!valid ? (
        <small id={id} role="alert">
          请输入 {min}–{props.max} 的整数{allowEmpty ? '或留空' : ''}；当前修改尚未保存。
        </small>
      ) : null}
    </label>
  );
}
