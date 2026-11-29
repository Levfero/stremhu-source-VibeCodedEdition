import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'
import { ScrollTextIcon } from 'lucide-react'

import { Button } from '@/shared/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/shared/components/ui/card'
import {
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemTitle,
} from '@/shared/components/ui/item'
import { getDiagnosticsState } from '@/shared/queries/diagnostics'

export function LogsInfo() {
  const { data: state } = useQuery(getDiagnosticsState)

  const summary = state?.enabled
    ? '🟡 Az akadásfigyelő be van kapcsolva'
    : 'Figyelmeztetések és hibák'

  return (
    <Card>
      <CardHeader>
        <CardTitle>Napló és diagnosztika</CardTitle>
        <CardDescription>
          A szerver naplója és ideiglenes akadásfigyelő
        </CardDescription>
      </CardHeader>
      <CardContent>
        <Item className="p-0">
          <ItemContent>
            <ItemTitle>{summary}</ItemTitle>
            <ItemDescription>
              Hibakereséshez; a napló újraindításkor törlődik.
            </ItemDescription>
          </ItemContent>
          <ItemActions>
            <Button
              size="icon-sm"
              className="rounded-full"
              aria-label="Napló megnyitása"
              asChild
            >
              <Link to="/dashboard/system/logs">
                <ScrollTextIcon />
              </Link>
            </Button>
          </ItemActions>
        </Item>
      </CardContent>
    </Card>
  )
}
