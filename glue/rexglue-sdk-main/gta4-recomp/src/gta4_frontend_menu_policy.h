#pragma once

#include <array>
#include <cstddef>
#include <cstdint>

namespace gta4::frontend_menu::policy {

constexpr uint16_t kRetailListSlotCapacity = 20;
constexpr std::size_t kInlineKeyCapacity = 16;

constexpr bool FitsInlineKey(std::size_t size) noexcept {
  return size < kInlineKeyCapacity;
}

enum class Page : uint8_t {
  kDisabled,
  kPrimary,
  kAdvanced,
};

enum class PauseTabDirection : int8_t {
  kPrevious = -1,
  kNext = 1,
};

enum class PauseTabShoulderEdge : uint8_t {
  kNone,
  kPrevious,
  kNext,
  kSimultaneous,
};

// Screens that the retail tab bar handler (sub_8214F230) cycles through,
// read from its two jump tables: offline 3 > 2 > 4 > 5 > 7 > 8 > 0 > 3, in a
// network session 3 > 2 > 5 > 7 > 8 > 1 > 3. Screens 6 and 9 are not tabs.
constexpr std::array<uint32_t, 8> kPauseTabScreens = {0, 1, 2, 3, 4, 5, 7, 8};

constexpr bool IsPauseTabScreen(uint32_t screen) noexcept {
  for (uint32_t candidate : kPauseTabScreens) {
    if (candidate == screen) {
      return true;
    }
  }
  return false;
}

constexpr PauseTabShoulderEdge ClassifyPauseTabShoulderEdge(
    bool previous_left_down, bool previous_right_down, bool left_down,
    bool right_down) noexcept {
  const bool left_pressed = left_down && !previous_left_down;
  const bool right_pressed = right_down && !previous_right_down;
  if (left_pressed && right_pressed) {
    return PauseTabShoulderEdge::kSimultaneous;
  }
  if (left_pressed) {
    return PauseTabShoulderEdge::kPrevious;
  }
  if (right_pressed) {
    return PauseTabShoulderEdge::kNext;
  }
  return PauseTabShoulderEdge::kNone;
}

// The shoulder buttons switch tabs by running the retail tab bar handler
// with its own left/right navigation queries answered, so the tab order, the
// highlighted header tab (tab bar state +24) and the per-tab side effects stay
// retail. These are the return addresses of its sub_8224FFC8 event queries.
constexpr uint32_t kTabBarHandlerAddress = 0x8214F230;
constexpr uint32_t kTabBarLeftQueryReturn = 0x8214F264;   // event 2
constexpr uint32_t kTabBarRightQueryReturn = 0x8214F3D4;  // event 3
constexpr uint32_t kTabBarSelectQueryReturn = 0x8214F614;  // event 8
constexpr uint32_t kFrontendEventLeft = 2;
constexpr uint32_t kFrontendEventRight = 3;

enum class ForcedQuery : uint8_t {
  kNotForced,  // not part of a shoulder-driven handler call: query normally
  kPressed,
  kReleased,
};

// While the handler runs for a shoulder press, its query for the requested
// direction reports a press and every other query in it reports none, so a
// held D-pad or the select query cannot add a second action to the same call.
constexpr ForcedQuery ResolveForcedTabQuery(bool forcing, PauseTabDirection direction,
                                            uint32_t caller, uint32_t event) noexcept {
  if (!forcing) {
    return ForcedQuery::kNotForced;
  }
  const bool left = caller == kTabBarLeftQueryReturn && event == kFrontendEventLeft;
  const bool right = caller == kTabBarRightQueryReturn && event == kFrontendEventRight;
  if ((left && direction == PauseTabDirection::kPrevious) ||
      (right && direction == PauseTabDirection::kNext)) {
    return ForcedQuery::kPressed;
  }
  if (left || right || caller == kTabBarSelectQueryReturn) {
    return ForcedQuery::kReleased;
  }
  return ForcedQuery::kNotForced;
}

struct StockLayout {
  uint32_t rows = 0;
  uint16_t count = 0;
  uint16_t capacity = 0;
  uint16_t sentinel_index = 0;
};

struct NativePageSlice {
  std::size_t first_item = 0;
  std::size_t item_count = 0;
  bool has_previous = false;
  bool has_next = false;

  constexpr std::size_t RowCount() const noexcept {
    constexpr std::size_t kSaveBackAndSentinelRows = 3;
    return item_count + kSaveBackAndSentinelRows + (has_previous ? 1 : 0) +
           (has_next ? 1 : 0);
  }
};

constexpr NativePageSlice PlanNativePage(std::size_t total_items,
                                         std::size_t first_item) noexcept {
  if (first_item >= total_items) {
    return {};
  }
  constexpr std::size_t kSaveBackAndSentinelRows = 3;
  const bool has_previous = first_item != 0;
  const std::size_t remaining = total_items - first_item;
  const std::size_t last_page_capacity =
      kRetailListSlotCapacity - kSaveBackAndSentinelRows - (has_previous ? 1 : 0);
  const bool has_next = remaining > last_page_capacity;
  const std::size_t item_capacity = last_page_capacity - (has_next ? 1 : 0);
  return {
      .first_item = first_item,
      .item_count = remaining < item_capacity ? remaining : item_capacity,
      .has_previous = has_previous,
      .has_next = has_next,
  };
}

constexpr bool CanInstallPrimary(const StockLayout& layout) noexcept {
  return layout.rows != 0 && layout.count != 0 && layout.sentinel_index + 1 == layout.count &&
         layout.count <= layout.capacity && layout.count + 1 <= kRetailListSlotCapacity;
}

constexpr bool CanBuildAdvanced(std::size_t row_count) noexcept {
  return row_count != 0 && row_count <= kRetailListSlotCapacity;
}

struct SelectionViewport {
  std::size_t first = 0;
  std::size_t end = 0;

  constexpr std::size_t Size() const noexcept { return end - first; }
};

constexpr bool IsSliderRowVisible(int32_t row, std::size_t first,
                                  std::size_t visible_capacity) noexcept {
  return row >= 0 && static_cast<std::size_t>(row) >= first &&
         static_cast<std::size_t>(row) - first < visible_capacity;
}

inline double SliderStartY(double row_height, double top,
                           std::size_t first) noexcept {
  // Match retail's single-precision row arithmetic before the draw helper
  // applies the screen/aspect transform to the slider rectangles.
  return double(float(float(row_height + top) - float(row_height * double(first))));
}

constexpr SelectionViewport FollowSelectionViewport(std::size_t item_count,
                                                     std::size_t visible_capacity,
                                                     std::size_t selected,
                                                     std::size_t previous_first) noexcept {
  if (item_count == 0 || visible_capacity == 0) {
    return {};
  }
  if (visible_capacity >= item_count) {
    return {.first = 0, .end = item_count};
  }

  const std::size_t clamped_selected = selected < item_count ? selected : item_count - 1;
  const std::size_t maximum_first = item_count - visible_capacity;
  std::size_t first = previous_first < maximum_first ? previous_first : maximum_first;
  if (clamped_selected < first) {
    first = clamped_selected;
  } else if (clamped_selected - first >= visible_capacity) {
    first = clamped_selected - visible_capacity + 1;
  }
  return {.first = first, .end = first + visible_capacity};
}

constexpr bool OwnsDescriptor(Page page, uint32_t published_rows, uint32_t primary_rows,
                              uint32_t advanced_rows) noexcept {
  switch (page) {
    case Page::kPrimary:
      return primary_rows != 0 && published_rows == primary_rows;
    case Page::kAdvanced:
      return advanced_rows != 0 && published_rows == advanced_rows;
    case Page::kDisabled:
      return false;
  }
  return false;
}

constexpr bool ShouldFreeGuestAllocation(bool owns_published_descriptor,
                                         uint32_t allocation) noexcept {
  return owns_published_descriptor && allocation != 0;
}

constexpr bool ShouldRestorePrimaryBeforeSwitch(Page page, uint32_t target_screen,
                                                uint32_t display_screen) noexcept {
  return page == Page::kAdvanced && target_screen != display_screen;
}

}  // namespace gta4::frontend_menu::policy
