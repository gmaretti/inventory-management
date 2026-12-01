<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
    </div>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="error" class="error">{{ error }}</div>
    <div v-else>
      <p class="filters-note">{{ t('restocking.filtersNote') }}</p>

      <div v-if="successOrder" class="banner banner-success">
        {{ t('restocking.success', { orderNumber: successOrder.order_number, date: formatDate(successOrder.expected_delivery) }) }}
        <router-link to="/orders" class="banner-link">{{ t('restocking.viewOrders') }}</router-link>
      </div>
      <div v-if="submitError" class="banner banner-error">{{ submitError }}</div>

      <div class="card budget-card">
        <div class="budget-row">
          <label for="budget-slider" class="budget-label">{{ t('restocking.budget') }}</label>
          <span class="budget-value">{{ formatCurrency(budget, currentCurrency) }}</span>
        </div>
        <input
          id="budget-slider"
          v-model.number="budget"
          type="range"
          min="0"
          max="500000"
          step="5000"
          class="budget-slider"
        />
        <p class="budget-hint">{{ t('restocking.budgetHint') }}</p>
      </div>

      <div class="stats-grid">
        <div class="stat-card">
          <div class="stat-label">{{ t('restocking.summary.totalCost') }}</div>
          <div class="stat-value">{{ formatCurrencyWithDecimals(totalCost, currentCurrency, 2) }}</div>
        </div>
        <div class="stat-card success">
          <div class="stat-label">{{ t('restocking.summary.budgetRemaining') }}</div>
          <div class="stat-value">{{ formatCurrencyWithDecimals(budgetRemaining, currentCurrency, 2) }}</div>
        </div>
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.summary.itemsSelected') }}</div>
          <div class="stat-value">{{ selectedCount }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('restocking.summary.longestLeadTime') }}</div>
          <div class="stat-value">{{ t('restocking.days', { days: longestLeadTime }) }}</div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.recommendations') }}</h3>
          <button class="place-order-btn" :disabled="!canSubmit" @click="placeOrder">
            {{ submitting ? t('restocking.placing') : t('restocking.placeOrder') }}
          </button>
        </div>
        <div class="table-container">
          <table>
            <thead>
              <tr>
                <th>{{ t('restocking.table.include') }}</th>
                <th>{{ t('restocking.table.sku') }}</th>
                <th>{{ t('restocking.table.itemName') }}</th>
                <th>{{ t('restocking.table.trend') }}</th>
                <th>{{ t('restocking.table.quantity') }}</th>
                <th>{{ t('restocking.table.unitCost') }}</th>
                <th>{{ t('restocking.table.lineTotal') }}</th>
                <th>{{ t('restocking.table.leadTime') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in rows" :key="row.item_sku" :class="{ dimmed: row.qty === 0 }">
                <td>
                  <input
                    type="checkbox"
                    :checked="!excluded.has(row.item_sku)"
                    @change="toggleExcluded(row.item_sku)"
                  />
                </td>
                <td><strong>{{ row.item_sku }}</strong></td>
                <td>{{ translateProductName(row.item_name) }}</td>
                <td>
                  <span :class="['badge', row.trend]">{{ t(`trends.${row.trend}`) }}</span>
                </td>
                <td>
                  <strong>{{ row.qty }}</strong>
                  <span class="muted"> {{ t('restocking.ofForecast', { forecast: row.forecasted_demand }) }}</span>
                </td>
                <td>{{ formatCurrencyWithDecimals(row.unit_cost, currentCurrency, 2) }}</td>
                <td><strong>{{ formatCurrencyWithDecimals(row.lineTotal, currentCurrency, 2) }}</strong></td>
                <td>{{ t('restocking.days', { days: row.lead_time_days }) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, watch, onMounted } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrency, formatCurrencyWithDecimals } from '../utils/currency'

// Priority order of demand trends: lower rank is funded first
const TREND_RANK = { increasing: 0, stable: 1, decreasing: 2 }

export default {
  name: 'Restocking',
  setup() {
    const { t, currentCurrency, currentLocale, translateProductName } = useI18n()

    const loading = ref(true)
    const error = ref(null)
    const forecasts = ref([])
    const budget = ref(100000)
    // SKUs the user has unticked; their budget flows to lower-ranked items
    const excluded = ref(new Set())
    const submitting = ref(false)
    const submitError = ref(null)
    const successOrder = ref(null)
    // Set after a successful submit so the same plan can't be ordered twice by a
    // second click; cleared as soon as the user changes the budget or selection.
    const justSubmitted = ref(false)

    // Growth ratio of forecast vs current demand (0 if current demand is 0 to avoid division by zero)
    const growth = (f) => (f.current_demand > 0 ? (f.forecasted_demand - f.current_demand) / f.current_demand : 0)

    // Forecasts ranked by priority: trend rank first (increasing > stable > decreasing),
    // then by growth descending within the same trend.
    const ranked = computed(() => {
      return [...forecasts.value].sort((a, b) => {
        const rankDiff = (TREND_RANK[a.trend] ?? 3) - (TREND_RANK[b.trend] ?? 3)
        if (rankDiff !== 0) return rankDiff
        return growth(b) - growth(a)
      })
    })

    // Greedy allocation in priority order over non-excluded items:
    //   qty = min(forecasted_demand, floor(remaining / unit_cost))
    // so a lower-priority item can be funded partially with whatever budget is left.
    // Math is done in integer cents to avoid float rounding pushing the total over budget.
    // Excluded or unfunded rows are kept in the list with qty 0 so they can be re-included.
    const rows = computed(() => {
      let remainingCents = Math.round(budget.value * 100)
      return ranked.value.map((f) => {
        let qty = 0
        const unitCents = Math.round(f.unit_cost * 100)
        if (!excluded.value.has(f.item_sku) && unitCents > 0) {
          qty = Math.min(f.forecasted_demand, Math.floor(remainingCents / unitCents))
          remainingCents -= qty * unitCents
        }
        return { ...f, qty, lineTotal: (qty * unitCents) / 100 }
      })
    })

    const selectedRows = computed(() => rows.value.filter(r => r.qty > 0))
    const totalCost = computed(() => selectedRows.value.reduce((sum, r) => sum + Math.round(r.lineTotal * 100), 0) / 100)
    const budgetRemaining = computed(() => Math.max(0, Math.round((budget.value - totalCost.value) * 100) / 100))
    const selectedCount = computed(() => selectedRows.value.length)
    // The order arrives when its slowest line does
    const longestLeadTime = computed(() => Math.max(0, ...selectedRows.value.map(r => r.lead_time_days)))
    const canSubmit = computed(() => selectedCount.value > 0 && !submitting.value && !justSubmitted.value)

    const toggleExcluded = (sku) => {
      // Replace the Set so the change triggers reactivity
      const next = new Set(excluded.value)
      if (next.has(sku)) next.delete(sku)
      else next.add(sku)
      excluded.value = next
    }

    const formatDate = (dateString) => {
      const date = new Date(dateString)
      if (isNaN(date.getTime())) return ''
      return date.toLocaleDateString(currentLocale.value === 'ja' ? 'ja-JP' : 'en-US', {
        year: 'numeric',
        month: 'short',
        day: 'numeric'
      })
    }

    const loadForecasts = async () => {
      try {
        loading.value = true
        forecasts.value = await api.getDemandForecasts()
      } catch (err) {
        error.value = t('restocking.errors.load') + ': ' + err.message
      } finally {
        loading.value = false
      }
    }

    const placeOrder = async () => {
      if (!canSubmit.value) return
      submitting.value = true
      submitError.value = null
      successOrder.value = null
      try {
        // Amounts are always sent in USD regardless of display currency
        successOrder.value = await api.createRestockingOrder({
          budget: budget.value,
          items: selectedRows.value.map(r => ({
            item_sku: r.item_sku,
            item_name: r.item_name,
            quantity: r.qty,
            unit_cost: r.unit_cost,
            lead_time_days: r.lead_time_days
          }))
        })
        justSubmitted.value = true
      } catch (err) {
        submitError.value = err.response?.data?.detail || t('restocking.errors.submit')
      } finally {
        submitting.value = false
      }
    }

    // Editing the plan starts a new order: re-enable Place Order and drop a stale error
    watch([budget, excluded], () => {
      justSubmitted.value = false
      submitError.value = null
    })

    onMounted(loadForecasts)

    return {
      t,
      currentCurrency,
      translateProductName,
      formatCurrency,
      formatCurrencyWithDecimals,
      loading,
      error,
      budget,
      excluded,
      rows,
      totalCost,
      budgetRemaining,
      selectedCount,
      longestLeadTime,
      canSubmit,
      submitting,
      submitError,
      successOrder,
      toggleExcluded,
      formatDate,
      placeOrder
    }
  }
}
</script>

<style scoped>
.filters-note {
  font-size: 0.813rem;
  color: #64748b;
  margin-bottom: 1rem;
}

.budget-card {
  padding: 1.5rem;
  margin-bottom: 1.5rem;
}

.budget-row {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: 0.75rem;
}

.budget-label {
  font-size: 0.875rem;
  font-weight: 600;
  color: #64748b;
  text-transform: uppercase;
  letter-spacing: 0.05em;
}

.budget-value {
  font-size: 1.5rem;
  font-weight: 700;
  color: #0f172a;
}

.budget-slider {
  width: 100%;
}

.budget-hint {
  margin-top: 0.5rem;
  font-size: 0.813rem;
  color: #64748b;
}

.banner {
  padding: 0.75rem 1rem;
  border-radius: 8px;
  margin-bottom: 1rem;
  font-size: 0.875rem;
}

.banner-success {
  background: #d1fae5;
  border: 1px solid #10b981;
  color: #065f46;
}

.banner-error {
  background: #fee2e2;
  border: 1px solid #ef4444;
  color: #991b1b;
}

.banner-link {
  margin-left: 0.75rem;
  font-weight: 600;
  color: inherit;
  text-decoration: underline;
}

.place-order-btn {
  background: #0f172a;
  color: white;
  border: none;
  border-radius: 6px;
  padding: 0.5rem 1.25rem;
  font-weight: 600;
  cursor: pointer;
}

.place-order-btn:disabled {
  background: #cbd5e1;
  cursor: not-allowed;
}

/* Excluded / unfunded rows stay visible but greyed out */
tr.dimmed td {
  color: #94a3b8;
}

.muted {
  color: #64748b;
  font-size: 0.813rem;
}
</style>
