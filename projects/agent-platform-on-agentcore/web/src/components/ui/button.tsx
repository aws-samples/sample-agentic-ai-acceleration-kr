import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";

import { cn } from "@/lib/utils";

const buttonVariants = cva(
  [
    "inline-flex shrink-0 items-center justify-center gap-1.5 whitespace-nowrap",
    "rounded-md text-sm font-medium tracking-snug",
    "transition-[background-color,border-color,color,box-shadow,transform] duration-150 ease-snap",
    // A 1px press keeps clicks feeling physical without shifting layout.
    "active:translate-y-px",
    "disabled:pointer-events-none disabled:opacity-45",
    "outline-none focus-visible:ring-2 focus-visible:ring-ring/60 focus-visible:ring-offset-1 focus-visible:ring-offset-background",
    "[&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
    "aria-invalid:border-destructive aria-invalid:ring-2 aria-invalid:ring-destructive/25",
  ],
  {
    variants: {
      variant: {
        /* Filled brand. `bg-primary` used to resolve to a phantom variable and
           rendered transparent, which is why primary actions looked white. */
        default:
          "border border-primary bg-primary text-primary-foreground hover:border-primary-hover hover:bg-primary-hover",
        destructive:
          "border border-destructive bg-destructive text-destructive-foreground shadow-xs hover:bg-destructive/90",
        /* The workhorse secondary: a white control on a light hairline with a
           hint of shadow. Hover greys — only the primary is filled. */
        outline:
          "border border-border bg-card text-foreground shadow-xs hover:border-border-strong hover:bg-accent",
        /*
         * Brand-tinted, filling in on hover.
         *
         * For a repeated action inside a list or grid. `default` is right for the
         * one true page action, but the registry grid renders fourteen of these
         * at once, and fourteen filled brand buttons made the page read as a
         * wall of colour with no focal point — they were also louder than
         * Register, the actual primary action in the header. This keeps them
         * legible and clearly clickable while leaving the solid fill to mean
         * "the main thing on this screen".
         */
        brand:
          "border border-primary/40 bg-primary-tint text-primary hover:border-primary hover:bg-primary hover:text-primary-foreground",
        secondary:
          "border border-transparent bg-accent text-secondary-foreground hover:bg-border",
        ghost:
          "border border-transparent text-foreground/75 hover:bg-accent hover:text-accent-foreground",
        link: "text-primary underline-offset-4 hover:text-primary-hover hover:underline",
      },
      size: {
        default: "h-9 px-4 has-[>svg]:pl-3.5 has-[>svg]:pr-4",
        sm: "h-8 gap-1.5 px-3.5 text-xs has-[>svg]:pl-3 has-[>svg]:pr-3.5",
        lg: "h-11 px-6 text-base has-[>svg]:pl-5 has-[>svg]:pr-6",
        icon: "size-9",
        "icon-sm": "size-7",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  }
);

function Button({
  className,
  variant,
  size,
  asChild = false,
  ...props
}: React.ComponentProps<"button"> &
  VariantProps<typeof buttonVariants> & {
    asChild?: boolean;
  }) {
  const Comp = asChild ? Slot : "button";

  return (
    <Comp
      data-slot="button"
      className={cn(buttonVariants({ variant, size, className }))}
      {...props}
    />
  );
}

export { Button, buttonVariants };
