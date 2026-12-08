export function approvalStatusText(value: unknown) {
  switch (value) {
    case 'pending':
      return '待确认';
    case 'approved':
      return '已确认';
    case 'rejected':
      return '已拒绝';
    case 'expired':
      return '已过期';
    case 'cancelled':
    case 'canceled':
      return '已取消';
    default:
      return '待确认';
  }
}
